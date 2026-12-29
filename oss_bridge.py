#!/usr/bin/env python3
"""用一台临时 Debian 抢占实例把 Alpine 镜像从 CDN 搬到 OSS（本机上行太慢时用）。

流程: 建临时实例(带公网IP) -> ssh 进去 curl 下载 + 校验 -> 用预签名 PUT URL 走 OSS 内网上传 -> 释放临时实例。
AK/SK 不会进入临时实例，只有带签名的临时 URL。
"""
import argparse
import datetime
import hashlib
import subprocess
import sys
import time
import uuid
from pathlib import Path

import oss2

import provision as P
from aliyun_common import ApiError, ecs, err_str, load_config, load_state, make_client, save_state

FILES = [  # (本地文件名, 下载 URL, 哈希算法)
    ("generic_alpine-3.22.5-x86_64-bios-cloudinit-r0.qcow2",
     "https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/cloud/generic_alpine-3.22.5-x86_64-bios-cloudinit-r0.qcow2", "sha512"),
    ("alpine-virt-3.22.6-x86_64.iso",
     "https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/x86_64/alpine-virt-3.22.6-x86_64.iso", "sha256"),
]


def log(msg):
    print(f"[{datetime.datetime.now():%H:%M:%S}] {msg}", flush=True)


def file_hash(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local-dir", default=None, help="本地已下载好的镜像目录（用于取哈希）")
    ap.add_argument("--keep", action="store_true", help="完成后不释放临时实例")
    ap.add_argument("--cleanup", action="store_true", help="只释放 state 里记录的临时实例")
    args = ap.parse_args()
    if not args.cleanup and not args.local_dir:
        ap.error("--local-dir is required unless --cleanup is specified")

    defaults, accounts = load_config()
    key, acc = next(iter(accounts.items()))
    client, region = make_client(acc, defaults)
    st = load_state(acc)

    if args.cleanup:
        bid = st.get("bridge_instance_id")
        if bid:
            existing = P.instance_info(client, region, bid)
            if existing:
                ecs(client, "DeleteInstance", InstanceId=bid, Force="true")
                P.wait(lambda: P.instance_info(client, region, bid) is None, "临时实例释放", {True}, timeout=300, every=5)
            st.pop("bridge_instance_id", None)
            st.pop("bridge_pending_client_token", None)
            save_state(key, st)
            log(f"已确认释放临时实例 {bid}")
        return

    bucket_name = st["oss_bucket"]
    auth = oss2.Auth(acc["access_key_id"], acc["access_key_secret"])
    pub = oss2.Bucket(auth, f"https://oss-{region}.aliyuncs.com", bucket_name, enable_crc=True, connect_timeout=120)
    internal = oss2.Bucket(auth, f"https://oss-{region}-internal.aliyuncs.com", bucket_name, enable_crc=True)

    jobs = []
    for name, url, algo in FILES:
        local = Path(args.local_dir) / name
        size = local.stat().st_size
        if pub.object_exists(name) and pub.head_object(name).content_length == size:
            log(f"OSS 已有 {name}，跳过")
            continue
        jobs.append((name, url, algo, file_hash(local, algo), size, internal.sign_url("PUT", name, 3600)))
    if not jobs:
        log("没有需要搬运的文件")
        return

    # 临时实例
    zone = st["zone"]
    vsw = st[f"vswitch_{zone}"]
    bid = st.get("bridge_instance_id")
    if not bid or not P.instance_info(client, region, bid):
        image = P.pick_public_image(client, region, "debian_12_")
        token = st.get("bridge_pending_client_token")
        if not token:
            token = f"cdt-bridge-{uuid.uuid4().hex}"
            st["bridge_pending_client_token"] = token
            save_state(key, st)
        r = ecs(client, "RunInstances", RegionId=region, ZoneId=zone, ImageId=image, InstanceType="ecs.e-c2m1.large",
                SecurityGroupId=st["sg_id"], VSwitchId=vsw, InstanceName="cdt-bridge", HostName="cdt-bridge",
                KeyPairName=st["keypair"], InstanceChargeType="PostPaid", SpotStrategy="SpotAsPriceGo",
                InternetChargeType="PayByTraffic", InternetMaxBandwidthOut=100, Amount=1,
                ClientToken=token,
                **{"SystemDisk.Category": "cloud_essd_entry", "SystemDisk.Size": 20})
        bid = r["InstanceIdSets"]["InstanceIdSet"][0]
        st["bridge_instance_id"] = bid
        st.pop("bridge_pending_client_token", None)
        save_state(key, st)
        log(f"创建临时实例 {bid}，等待运行...")
    try:
        current = P.instance_info(client, region, bid)
        if current and current.get("Status") == "Stopped":
            ecs(client, "StartInstances", RegionId=region, InstanceIds=[bid])
        P.wait(lambda: (P.instance_info(client, region, bid) or {}).get("Status"), "临时实例", {"Running"})
        ip = (P.instance_info(client, region, bid).get("PublicIpAddress", {}).get("IpAddress") or [None])[0]
        log(f"临时实例 {bid} 公网 IP {ip}")

        ssh = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=10",
               "-o", "LogLevel=ERROR", f"root@{ip}"]
        for i in range(30):
            if subprocess.run(ssh + ["true"], capture_output=True).returncode == 0:
                break
            time.sleep(5)
        else:
            raise RuntimeError("SSH 一直连不上临时实例；检查安全组是否允许当前管理 IP")

        log("SSH 已连通，开始在实例内下载并上传")
        script = ["set -e", "cd /tmp"]
        for name, url, algo, digest, size, signed in jobs:
            script += [
                f'echo "== {name}"',
                f'curl -fsSL --retry 3 -o "{name}" "{url}"',
                f'echo "{digest}  {name}" | {algo}sum -c -',
                f'curl -fsS -X PUT -T "{name}" -H "Content-Type:" "{signed}" -o /dev/null -w "upload http=%{{http_code}}\\n"',
            ]
        res = subprocess.run(ssh + ["bash", "-s"], input="\n".join(script) + "\n",
                              capture_output=True, text=True, timeout=900)
        print(res.stdout)
        if res.returncode != 0:
            print(res.stderr[-2000:])
            raise RuntimeError(f"实例内执行失败，退出码 {res.returncode}")

        for name, url, algo, digest, size, signed in jobs:
            meta = pub.head_object(name) if pub.object_exists(name) else None
            got = meta.content_length if meta else None
            log(f"OSS {name}: {got} bytes ({'OK' if got == size else '大小不符!'})")
            if got != size:
                raise RuntimeError(f"OSS 对象 {name} 上传后大小校验失败")
    finally:
        if not args.keep:
            try:
                if P.instance_info(client, region, bid):
                    ecs(client, "DeleteInstance", InstanceId=bid, Force="true")
                    P.wait(lambda: P.instance_info(client, region, bid) is None,
                           "临时实例释放", {True}, timeout=300, every=5)
                st.pop("bridge_instance_id", None)
                st.pop("bridge_pending_client_token", None)
                save_state(key, st)
                log(f"已确认释放临时实例 {bid}")
            except Exception as cleanup_error:
                log(f"警告：自动释放临时实例失败，保留 state 记录；可运行 --cleanup 重试：{cleanup_error}")



if __name__ == "__main__":
    main()
