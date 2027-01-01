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

## 反向代理（Lucky / nginx）

服务同时监听两个端口：

| 端口 | 协议            | 用途                     |
| ---- | --------------- | ------------------------ |
| 3878 | HTTPS（自签名） | 桌面图标、局域网直接访问 |
| 3879 | 明文 HTTP       | 给反向代理当上游         |

反代自己有正规证书，外部访问走 `https://域名`，浏览器就是安全上下文，WebGPU 一样可用。
所以反代的上游填 `http://<NAS 内网 IP>:3879` 即可，**不用**去关证书校验、也不用填 `https://…:3878`。
上游若填成 `http://…:3878`（往 TLS 端口发明文请求），Lucky 会直接回 502。

反代端口默认是 `3878 + 1`，可以用环境变量 `TAILFIN_HTTP_PORT` 改；设成 `0` 关掉这个监听。

## 地图瓦片来源（应用设置里的选项）

Tailfin 的地形高程、卫星影像、夜间灯光默认由浏览器直连境外服务
（`s3.amazonaws.com/elevation-tiles-prod`、`server.arcgisonline.com` 等）。客户端访问不了这些站点时，
可以让 NAS 代取：安装后进入应用中心的「应用设置 → 运行设置」，在「地图瓦片来源」里选：

| 选项            | 行为                                                                         |
| --------------- | ---------------------------------------------------------------------------- |
| 自动（默认）    | 启动时用一张小瓦片探测直连，1.5 秒不通就整层改成走 NAS；结果在浏览器里记一天 |
| 始终直连        | 不探测，全部直连境外服务                                                     |
| 始终走 NAS 转发 | 不探测，全部经 `/tiles/<provider>/...` 由 NAS 取                             |

「瓦片缓存上限（MB）」默认 2048，超出后按最久未用清理，缓存在 `${TRIM_PKGVAR}/tiles-cache`。
端点 `/tiles/{dem|dem-alt|imagery|imagery-alt|night}/...` 与上游路径一一对应，
服务端会校验 provider 白名单和路径，不做任意 URL 转发。

改完设置后重开一次页面即可生效；`/app-config.json` 会返回当前策略，方便排查。

目前还没接入中转的：`tiles.openfreemap.org`（城市建筑、林地矢量瓦片）和地名搜索
（`photon.komoot.io`、`nominatim.openstreetmap.org`），这两块在客户端无外网时会缺失或不可用，
地形和卫星影像不受影响。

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

应用只监听两个端口（3878 HTTPS / 3879 明文 HTTP），
不申请共享目录，不写系统目录，数据只有 `${TRIM_PKGVAR}` 下的证书和日志。

## 注意

- 世界地形与卫星影像在运行时从外部瓦片服务拉取，**需要 NAS 所在网络能上外网**；
  断网时仍能进场景，但地表是空的。
- 端口被占用时应用中心会拒绝启动，改端口需同时改 `manifest` 的 `service_port`
  和 `app/ui/config` 的 `port`。
