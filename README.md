# Claude Desktop 稳定版镜像

从 Anthropic 桌面更新接口发现 Windows x64、Windows ARM64、macOS 通用、Linux x64 和 Linux ARM64 五个安装包。五个入口指向相同版本才能组装 Release。上传附件共七个，其中包括五个安装包、`release-manifest.json` 及 `SHA256SUMS.txt`。

## 本地构建

使用 Python 3.12。替换参数中的 GitHub 仓库名以生成该仓库的下载入口。

```powershell
python -m unittest discover -s tests
python scripts/mirror.py --repo LiuShuKu/claude-app-mirror
```

产物在 `out/claude-app-v<版本>/assets/`。同级的 `notes.md` 是发布说明。传入 `--expected-version 18.57950.1` 可检查官方稳定通道是否仍为该版本。Windows 网络需要代理时，可给当前 shell 设置 HTTPS_PROXY。

每个安装包从 `downloads.claude.ai` 的版本固定 URL 获取，核对官方字节数以及响应头提供的 MD5，再计算 SHA-256。在各平台推送版本暂时不一致、网络中断、字节数或摘要不匹配时，本轮停止。Release 草稿验收可用 GitHub CLI 和随仓库提供的脚本执行。

```powershell
$tag = 'claude-app-v18.57950.1'
python scripts/release_assets.py --repo LiuShuKu/claude-app-mirror --tag $tag --directory "out/$tag/assets" --notes "out/$tag/notes.md"
```

## 定时同步

`Sync stable Claude Desktop` 每六小时在标准 Linux runner 检查一次，也支持手动运行。已发布版本经过官方元数据、GitHub 附件摘要和两份小清单的对照后，跳过大文件传输。新版先上传草稿，通过全部附件回下载校验后再发布。私有仓库的下载需要 GitHub 授权。

[Anthropic 桌面下载](https://claude.ai/download) · [对照的完整 Release](https://github.com/Wangnov/claude-app-mirror/releases/tag/claude-app-v18.57950.1)
