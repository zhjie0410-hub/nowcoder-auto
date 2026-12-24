# 牛客网自动投递（nowcoder-auto）

和 `shixiseng-auto` 并行的第二套自动投递：在**牛客网**搜索之前那批 20+ 家公司的实习岗位，筛选数据分析/数据科学/商业分析/策略运营/经营分析/策略分析/数据挖掘/数据运营方向，自动用**张浩杰-28届-实习六个月.pdf** 投递。

全程走牛客网内部接口，**不需要浏览器**（CI 里也不需要装 Playwright），所以跑得很快。

## 怎么工作

1. 按 `config.json` 里的 25 家公司逐个调用牛客搜索接口：
   `POST /np-api/u/job/square-search`，只留 `recruitType=2`（实习），
   再按「公司名匹配 + 方向关键词 + 排除词」过滤。
2. 用岗位标题、JD 里的技能词、城市、新鲜度打分，写入 `data/jobs.db`。
3. 读取 `GET /np-api/u/resume/job-resume`，**只选择附件简历**（默认 `张浩杰-28届-实习六个月.pdf`）；找不到就中止，**绝不使用「在线简历」**。
4. 对候选岗位调用 `POST /np-api/u/resume-deliver/deliver` 投递，记录到 `applications` 表。
5. 默认每次最多投 10 份、每天最多 20 份；同一岗位不会重复投。

## 文件

| 路径 | 说明 |
|---|---|
| `config.json` | 公司清单、方向关键词、排除词、投递上限、简历名 |
| `nowcoder/api.py` | 牛客接口封装（搜索/简历列表/投递） |
| `nowcoder/cli.py` | collect/apply/check/report 逻辑 + SQLite |
| `data/jobs.db` | 岗位库 + 投递记录（GitHub Actions 会自动回写） |
| `.github/workflows/nowcoder.yml` | 工作日 09/15/21 点（北京时间）自动跑 |

## 本地使用

```powershell
# Cookie：从已登录牛客的浏览器导出 cookies JSON（Playwright/Chrome 格式）
python -m nowcoder --cookies D:\tmp\nowcoder_cookies.json check
python -m nowcoder --cookies D:\tmp\nowcoder_cookies.json collect
python -m nowcoder --cookies D:\tmp\nowcoder_cookies.json apply --dry-run
python -m nowcoder --cookies D:\tmp\nowcoder_cookies.json apply --limit 5
python -m nowcoder --cookies D:\tmp\nowcoder_cookies.json report
```

也可以不传 `--cookies`，改用环境变量 `NOWCODER_COOKIES`（内容为 cookie JSON 字符串）。

## GitHub Actions

仓库 Secrets 需要一个：

- `NOWCODER_COOKIES`：牛客登录 Cookie（JSON 数组），用于投递接口。

工作流每天北京时间 **09:00 / 15:00 / 21:00**（周一~周五）运行；支持手动触发，参数：
- `mode`: `full`（默认）/ `collect` / `dryrun`
- `limit`: 本次最多投几份

## 数据

SQLite `data/jobs.db`：

- `jobs`：岗位（`job_id/title/company/city/salary/direction/publish_time/score/verdict/url/has_applied` 等）
- `applications`：投递记录（`job_id/company/title/status/note/created_at`），`status='sent'` 为成功

## 备注

- 岗位数据来自牛客搜索接口（`recruitType=2` 实习），同一岗位在不同城市会分别保存与投递。
- 如想按「公司+标题」去重（每个岗位只投一个城市），把 `config.json` 里 `match.dedupe_title` 改成 `true`。
- 默认沿用实习僧的排除公司（`飞未云科`、`万宝盛华`、`字节跳动`），想投字节就把它从 `match.exclude_companies` 里删掉。
