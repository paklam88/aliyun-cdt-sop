# 阿里云 CDT 保活 SOP

本仓库原始方案来自 cuber/aliyun-cdt-sop。V2 修复与安全加固在独立目录中维护，不覆盖原始版本。

## V2（建议新部署先阅读）

- [V2 说明与安全限制](v2/README.md)
- [V2 CDT 流量解析](v2/cdt_usage.py)
- [V2 保活控制器](v2/keepalive.py)
- [V2 单元测试](v2/tests/)

V2 主要改进：按 BusinessRegionId 分开计算内地 20GB 与非内地 200GB 免费额度；默认停机阈值为内地 16GB、非内地 180GB（非内地预留20GB；140/160/170GB分级日志预警），支持自定义且不超过对应额度；CDT API 数据异常时 fail-closed；连续三次有效读取后才恢复；停机只请求 StopCharging 并验证 StoppedMode；避免重叠执行；建机默认不开放公网 SSH、不创建共享带宽包、不静默降级抢占中断策略。

## 原始 SOP

原始安装步骤、RAM 角色、镜像导入及费用说明仍保留在 [原始执行手册](AGENTS.md) 和 docs/。注意：V2 分支的 provision.py 默认 SSH 入站关闭。如需 SSH，必须传入受限管理 IP，例如 --ssh-cidr 203.0.113.10/32。共享带宽包只有显式传入 --with-cbwp 才会创建。

## V2 测试

    python -m pip install -r requirements.txt
    python -m unittest discover -s v2/tests -v
    python -m py_compile *.py v2/*.py

测试不会创建、修改或释放阿里云资源。

## 重要限制

CDT 只提供用量统计和账单，不是网络限速器。API 数据有统计延迟，流量突发仍可能越过阈值。不要将自动停机视为硬性流量封顶。使用前请阅读 [V2 限制](v2/README.md#cdt-accounting-model-and-limitations)。
