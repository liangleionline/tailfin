# 飞牛 fnOS 安装包（FPK）

把 Tailfin 的静态产物打成飞牛 fnOS 应用中心的 `.fpk`，装到 NAS 后从桌面图标点开，
在新标签页里跑这个 WebGPU 飞行模拟器。桌面图标走的是 `type: url`（新标签页），
不是 fnOS 桌面里的内嵌窗口。

## 目录

```
fpk/
├── manifest              # 应用身份：appname / 版本 / 端口 / 图标名 / 更新说明
├── build-fpk.py          # 构建脚本：同步 dist → app/www → 打 app.tgz → 出 fpk
├── ICON.PNG              # 应用中心图标（256）
├── ICON_256.PNG          # 应用中心大图标（256）
├── cmd/                  # 生命周期脚本：main 负责启停，其余是安装/升级/卸载回调
├── config/
│   ├── privilege         # run-as package，独立用户 tailfin
│   └── resource          # 不申请共享目录
└── app/
    ├── ui/config         # 桌面入口：type=url、protocol=https、port=3878
    ├── ui/images/        # icon-64.png / icon-256.png
    ├── server/server.py  # 纯标准库静态服务（HTTPS + Range + 正确 MIME）
    └── www/              # 构建产物，打包时由 dist/ 同步进来，不入库
```

## 为什么是 HTTPS

`navigator.gpu` 只在安全上下文里存在：`https://` 或者 `localhost`。
浏览器用 `http://192.168.x.x:3878` 打开时拿不到 WebGPU，Tailfin 会停在
「飞行需要 WebGPU 支持」的提示页。所以服务默认用自签名证书起 TLS：

- 首次启动优先用 NAS 自带的 `openssl` 按本机 IP 生成证书，存在 `${TRIM_PKGVAR}/cert`；
- 没有 `openssl` 时退回包里自带的证书（`app/server/cert.pem`）；
- 浏览器第一次打开会提示「连接不是私密连接」，点「继续前往」即可，之后这个地址就记住放行了。

自签名证书不会被系统信任，但 HTTPS 本身就是安全上下文，放行后 WebGPU 正常可用。

## 构建

```sh
pnpm install
pnpm build            # 产出 dist/
python3 fpk/build-fpk.py
```

产物在 `fpk/dist/tailfin-<version>.fpk`。脚本自带校验和计算（`manifest` 的 `checksum`
是 `app.tgz` 的 MD5），不打签名，属自用包，飞牛手动安装时选「信任」即可。

`manifest` 里改版本号、`changelog` 后重新执行构建即可出新包；同步升级
`package.json` 的版本号能让网页里的版本标识一致。

## 安装

1. 飞牛管理界面 → 应用中心 → 右上角「手动安装」→ 选择 `.fpk`；
2. 安装完成后桌面出现「尾翼飞行」图标，点击图标会新开一个标签页；
3. 首次打开会提示证书不受信任，点「继续前往」；
4. 需要浏览器支持 WebGPU（Chrome / Edge 113+）并开启硬件加速。

应用不占端口冲突以外的系统资源：只监听 `service_port`（默认 3878），
不申请共享目录，不写系统目录，数据只有 `${TRIM_PKGVAR}` 下的证书和日志。

## 注意

- 世界地形与卫星影像在运行时从外部瓦片服务拉取，**需要 NAS 所在网络能上外网**；
  断网时仍能进场景，但地表是空的。
- 端口被占用时应用中心会拒绝启动，改端口需同时改 `manifest` 的 `service_port`
  和 `app/ui/config` 的 `port`。
