# Release Kit

让宿主项目通过 CLI、浏览器或本机 HTTP API 安装 GitHub Release 中的 ZIP 包。更新器独立于应用运行，最低支持 Python 3.7，仅使用标准库。在线更新还需要已登录的 GitHub CLI `gh`，并要求 Release 资产提供 SHA-256 摘要。

## 作为 Git 子模块接入

```sh
git submodule add https://github.com/untuitivist/release-kit.git third-parties/release-kit
git submodule update --init --recursive
```

在宿主根目录创建 `release.json`，参考 [example.json](example.json)。每个应用使用独立的持久化 `root`，把配置、数据库、日志和用户文件放在版本目录外。将运行目录加入宿主 `.gitignore`。父仓库提交 `.gitmodules` 和子模块指针即可固定更新器版本。

```json
{
  "repository": "OWNER/APP",
  "asset": "app-linux-amd64.zip",
  "root": ".runtime",
  "validate": ["python", "deploy.py", "validate", "{dir}"],
  "activate": ["python", "deploy.py", "activate", "{dir}"],
  "health": ["python", "deploy.py", "health", "{version}"],
  "stop": ["python", "deploy.py", "stop", "{dir}"],
  "timeout": 30
}
```

`deploy.py` 由宿主实现。所有命令都在配置所在目录执行，直接传递参数，退出码 0 表示成功。`{dir}` 是解包后的绝对路径，`{version}` 是标签。只使用受信任的发布源和配置。

| 命令 | 宿主职责 |
| --- | --- |
| validate | 可选。检查依赖、配置、插件兼容性，失败时旧服务继续运行 |
| activate | 幂等地启动或切换到指定目录，返回后由服务管理器维持进程。恢复旧版也调用此命令 |
| health | 检查服务可用且运行指定版本，失败后在 `timeout` 秒内重试 |
| stop | 首次部署失败时停止候选服务。首次接管已有服务前，先用当前稳定包执行一次 `install` 建立基线 |

发布稳定标签如 `v1.2.3`，把应用文件直接打入 ZIP 根目录，上传同名资产。私有仓库可使用有读取权限的 `GH_TOKEN`。`check` 查询最新稳定版，`update` 重新查询并安装高于当前版本的发布包。

```sh
python third-parties/release-kit/releasekit.py release.json check
python third-parties/release-kit/releasekit.py release.json update
python third-parties/release-kit/releasekit.py release.json status
python third-parties/release-kit/releasekit.py release.json rollback
```

## 本地试跑

在组件目录执行。示例将 ZIP 中的 `index.html` 原子发布到 `.runtime/public/index.html`。第二次安装后可以执行 `rollback`。

```powershell
Compress-Archive index.html demo.zip
$digest = (Get-FileHash demo.zip).Hash
python releasekit.py example.json install --zip demo.zip --version v1.0.0 --sha256 $digest
python releasekit.py example.json status
```

## 控制台与 API

设置环境变量 `RELEASE_KIT_TOKEN` 为随机管理令牌，再运行 `python releasekit.py example.json serve --port 8765`。打开 `http://127.0.0.1:8765` 输入令牌。示例中的 `OWNER/APP` 和资产名需要替换成宿主发布源才能在线检查和更新。

本机 HTTP API 支持 `POST /status`、`/check`、`/update`、`/rollback`、`/recover`，请求头使用 `Authorization: Bearer <管理令牌>`。操作同步返回 JSON。宿主网页通过已鉴权的后端调用，令牌保存在服务端。

## 恢复行为

同一运行目录只允许一次部署。切换前记录 `pending`，健康检查成功才提交 `current` 和 `previous`。激活或健康检查失败时自动恢复，恢复失败则保留 `pending`。意外中断后，启动 `serve`、执行 `recover` 或下次部署会先恢复。`status` 展示最后确认的部署记录。回滚只切换应用文件，数据库迁移需由宿主保证向后兼容。版本目录保留在磁盘上，同一标签只接受相同摘要的包。

运行 `python -m unittest -v` 验证本地部署流程。
