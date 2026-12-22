# PR Scout

每天从 AI infra 仓库里挑最多 5 个值得提 PR 的 issue，发到邮箱。只推荐**外部新人的 PR 真的会被合并**的仓库。

## 怎么选

1. **招聘要求定仓库**：统计了国内 1207 个、海外 424 个相关岗位点名哪些项目，见 [docs/jobs.md](docs/jobs.md)。
2. **合并率把关（每周重测）**：取 30–120 天前创建的 PR 样本，只看当时在该仓库还没有合并记录的外部作者。合并率低于 25%（招聘反复点名的仓库为 12%）、合并中位数超过 21 天或样本少于 8 个，就暂停；恢复后自动启用。
3. **去掉不能做的**：已指派、已有 PR、PR 被维护者关过、有人认领、作者自己要修、提问 / RFC、太旧。
4. **DeepSeek 打分**：其余 issue 全部由模型读正文和评论，从简历分量、契合度、把握三方面打分，7 分以上的才推送。同一个 issue 有新评论才重评。DeepSeek 不可用时直接报错，不会用别的办法凑数。
5. **自己的 PR**：外部 PR 有冲突、有人回复、7 天没动静或被关闭时提醒。

没有内容就不发邮件；运行失败由 GitHub Actions 通知。

## 本地使用

需要 Python 3.12+，无第三方依赖。用 `gh` 的登录状态。

```bash
DEEPSEEK_API_KEY=... python3 -m scout --dry-run   # 只预览，结果在 preview.html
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
