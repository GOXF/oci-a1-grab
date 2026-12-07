# oci-a1-grab

甲骨文云（OCI）ARM A1.Flex 抢机 + 原地升配脚本。实测东京：免费号 7 天提交 2849 次全是 `Out of host capacity`，升级 PAYG 后约 5 分钟抢到 2核/12G。

## 文件
| 文件 | 作用 |
|---|---|
| `grab_a1.py` | 抢机：每 10 秒查容量报告，有货立即提交；没货也每 125 秒提交一次；429 退避；抢到自停 |
| `resize_a1.py` | 原地升配：**运行中**改规格（不关机、不删机），每轮先试 4/24，再试 3/18；约 5 分钟一轮，带随机抖动和 429 退避（最长 30 分钟）；到 4/24 自停 |
| `guard.py` | 防超额：建配额策略锁 A1 规格 + 每月 1 美元预算、实际花费即邮件告警 |
| `notify.py` | 可选推送：设环境变量 `SCT_KEY`（Server酱）推微信，否则只打日志 |
| `params.example.json` | 参数模板，复制为 `params.json` 填自己的 OCID |
| `a1grab.service` / `a1resize.service` | systemd 服务单元 |

## 用法
```bash
mkdir -p ~/a1grab && cd ~/a1grab   # 把仓库文件放这里
python3 -m venv venv && venv/bin/pip install oci
cp params.example.json params.json   # 填 compartment / ad / image / subnet / ssh_pub
# ~/.oci/config 按官方文档配置 API Key
venv/bin/python guard.py 你的邮箱 2 12          # 先锁规格防扣费
sudo cp a1grab.service /etc/systemd/system/ && sudo systemctl enable --now a1grab
```
抢到后升配：在 `params.json` 填 `instance_id`，把配额改成 4/24（`guard.py` 已存在时去控制台改 quota 语句），再 `sudo systemctl enable --now a1resize`。

## 经验
- 两次提交间隔 60–70 秒 → 约 99% 被 429；≥120 秒 → 约 1%。脚本守 125 秒。
- 容量报告和提交不共用限流；但报告长期显示没货时别只看它，定时直接提交更有效。
- 升级 PAYG 是关键。付费租户每月免费额度为 3000 OCPU 时 + 18000 GB 时（官方价格页），即 4核/24G；免费租户为 2核/12G。PAYG 下 4/24 是否一直 0 扣费以你自己的账单为准，务必开预算告警。
- 升配成功时 OCI 会自动重启实例约 2 分钟，IP 不变；失败不影响原机器。

## 免责
自用脚本，风险自担。请遵守 OCI 服务条款，别把间隔调太短。
