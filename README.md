# PR Scout

每天从 AI infra 仓库里挑最多 5 个值得提 PR 的 issue，发到邮箱。只推荐**外部新人的 PR 真的会被合并**的仓库。

## 怎么选

1. **招聘要求定仓库**：统计了国内 1207 个、海外 424 个相关岗位点名哪些项目，见 [docs/jobs.md](docs/jobs.md)。
2. **合并率把关（每周重测）**：取 30–120 天前创建的 PR 样本，只看当时在该仓库还没有合并记录的外部作者。合并率低于 25%（招聘反复点名的仓库为 12%）、合并中位数超过 21 天或样本少于 8 个，就暂停；恢复后自动启用。
3. **去掉不能做的**：已指派、已有 PR、PR 被维护者关过、有人认领、作者自己要修、提问 / RFC、太旧。
4. **DeepSeek 初评**：其余 issue 全部由模型读正文和评论，从简历分量、契合度、把握三方面打分。同一个 issue 有新评论才重评。
5. **DeepSeek 复核**：初评 6 分以上的，再查出正文提到的 PR、改同一处代码的 PR、提交者其他 issue 被抢的情况、仓库近三周对外部 PR 的回应，交给模型开推理重新判断。已有 PR 在解决、有人要做、你的机器验证不了、要先定方案、对新人太难、维护者不需要的，一律不推；复核后仍有 7 分才推。没有这些硬伤、只差 1 分以内的，列在“差一点的”里（最多 3 个），由你决定。
6. **排序**：近三周外部 PR 有人回应的比例低于 30% 的仓库排在最后，每天最多推 1 个。
7. **跟踪**：邮件里列出最近 10 天推荐过的 issue 现在有没有人做；自己的外部 PR 有冲突、有人回复、7 天没动静或被关闭时提醒。

DeepSeek 不可用时直接报错，不会用别的办法凑数。
每天都发邮件：没有推荐时也说明筛了多少、为什么没过。当天没收到就是运行失败，GitHub Actions 会另外通知。

## 本地使用

需要 Python 3.12+，无第三方依赖。用 `gh` 的登录状态。

```bash
DEEPSEEK_API_KEY=... python3 -m scout --dry-run   # 只预览，结果在 preview.html
DEEPSEEK_API_KEY=... python3 -m scout --judge https://github.com/OWNER/REPO/issues/1   # 看模型怎么判断某个 issue
python3 -m unittest discover -s tests
```

## 部署

1. 在仓库 Secrets 里添加 `PROFILE`（你的背景，`gh secret set PROFILE < profile.md`）、`DEEPSEEK_API_KEY`、`SMTP_USER`、`SMTP_PASSWORD`（QQ 邮箱授权码）。
2. 在 GitHub 新建 fine-grained token：只选本仓库，权限只给 `Actions: Read and write`。
3. 在 [cron-job.org](https://cron-job.org/) 建两个任务，时区 Asia/Shanghai，每天 07:20 和 08:20（第二个用来补跑，当天跑过会自动跳过）：
   - URL：`https://api.github.com/repos/wianger/pr-scout/actions/workflows/daily.yml/dispatches`
   - 方法 `POST`，内容 `{"ref":"main"}`
   - 请求头 `Authorization: Bearer <token>`、`Accept: application/vnd.github+json`
   - 返回 2xx 就是触发成功

GitHub 自带的定时只做兜底，在 arxiv-digest 上实测会晚 6–9 小时。token 到期后要换新的，否则只剩兜底。

## 调整

- `config.toml`：仓库、门槛
- `profile.md`：给模型看的背景和机器配置，只在本地，不提交；改完要重新设置 Secret `PROFILE`

仓库公开，所以评语只出现在邮件里：`state/` 只存分数，日志只打印分数和链接。
