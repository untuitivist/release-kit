# 分发配置

所有相对路径以 JSON 文件所在目录为准。发布端在构建结束后执行，客户端只需要 `release.client.json`、宿主安装脚本和更新器。示例命令中的 `releasekit.py` 可替换成子模块路径。

## 发布多份相同安装包

`release.publish.json` 样例。公开单仓库可以只保留 `public`，去掉 `token_env`。私有源码同步到独立公开仓库时，在公开仓库先创建 main 分支，在构建环境通过 `PUBLIC_RELEASE_TOKEN` 传入该仓库的发布权限。只把面向用户的 ZIP 放进 artifacts。公开发布的清单和说明也应适合公开阅读。

```json
{
  "app": "demo", "channel": "stable", "parallel": true, "retries": 2,
  "artifacts": ["dist/windows-amd64.zip", "dist/linux-arm64.zip"],
  "publishers": [
    {"name":"internal","type":"github","repository":"ORG/PRIVATE"},
    {"name":"public","type":"github","repository":"ORG/DOWNLOADS","token_env":"PUBLIC_RELEASE_TOKEN"},
    {"name":"r2","type":"r2","bucket":"releases","prefix":"demo","endpoint":"https://ACCOUNT.r2.cloudflarestorage.com"},
    {"name":"s3","type":"s3","bucket":"archive-demo","region":"us-east-1","required":false},
    {"name":"disk","type":"local","path":"mirror"}
  ],
  "sources": [{"type":"github-private","name":"internal","repository":"ORG/PRIVATE"}]
}
```

```sh
python releasekit.py release.publish.json publish --version v1.2.3
python releasekit.py release.publish.json publish --retry-failed
python releasekit.py release.publish.json publish --version v1.2.3 --target disk
python releasekit.py release.publish.json sync --from internal --to r2 --version v1.2.3
```

发布或同步会在配置旁记录最近一次操作结果。重试沿用原命令和同一份构建产物。不同渠道先上传并验证版本文件，再发布清单或公开草稿。必需渠道准备失败会阻止切换。切换阶段跨服务无法原子提交，可用 `--retry-failed` 补齐。对同一通道串行发布，向历史目录同步时留意 `sync` 也会更新目标通道指针。GitHub 使用 latest，建议每个 GitHub 发布仓库使用一个通道。

R2/S3 发布端用现代 Python 安装 `boto3>=1.36`。凭据走 boto3 默认凭据链。若同一任务使用不同凭据，为每个目标配置独立 `profile`。HTTP 分发根路径提供 `stable.json` 和 `releases/v1.2.3/` 下同一清单与 ZIP。私有桶可在前面部署自己的授权服务。离线使用时将整个 mirror 目录复制到设备。

## 客户端

保留向导的安装命令和 root，用以下字段替换更新源。支持 `priority`、`fastest`（最先返回有效清单）、`manual`（再设置 `source` 为来源名）、`offline`（只用 local）。列表顺序用于同优先级排序。下载失败会尝试同版本同摘要的其他镜像。`asset` 可固定为 `app.zip`。

```json
{
  "app":"demo", "asset":"{os}-{arch}.zip", "strategy":"priority",
  "sources":[
    {"name":"edge","type":"http","url":"https://updates.example.org/demo","priority":1},
    {"name":"public","type":"github","repository":"ORG/DOWNLOADS","priority":2},
    {"name":"disk","type":"local","path":"mirror"}
  ]
}
```

## 签名

签名端和验签端安装 `cryptography`。生成 Ed25519 密钥时，将 32 字节原始私钥的 Base64 存入发布端密钥管理，把环境变量名写入发布配置 `"signing_key_env":"RELEASE_SIGNING_KEY"`。客户端配置 `public_key` 为原始 32 字节公钥的 Base64 即强制验签。未配置公钥时信任清单来源，仍校验 ZIP 的 SHA-256。签名覆盖去除 signature 字段后按键排序、紧凑序列化的 UTF-8 JSON，参考 `distribution.canonical`。

## 宿主扩展

在宿主仓库提供 Python 文件，配置 `{"name":"team","type":"custom","module":"release/team.py","class":"Provider"}`。类的构造参数为 `(settings, base)`，base 是配置目录 Path。方法失败时抛出异常。

* `sources` 中的 Provider 实现 `download(tag, name, output)`，把文件写入 output。tag 为 None 时获取通道清单。
* `publishers` 中的 Publisher 实现 `stage(tag, files)` 上传并校验列表中的 Path，`promote(tag, manifest)` 发布清单。
* 客户端的 `installer` 对象可指定 Installer 类，实现 `validate`、`activate`、`health`、`stop`，参数均为 `(directory, tag, timeout)`。失败时抛出 RuntimeError，超时由适配器执行。回滚调用旧版本的 activate。服务和 Docker 项目也可直接用命令数组调用宿主脚本。
