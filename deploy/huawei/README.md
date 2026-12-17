# TSP 个人版 · 华为云部署

**V1.4 新部署和升级请看 [Git 更新与云端共享](./V1.4.md)。** 下文仅供维护 1.3 旧实例时查阅。V1.4 使用 compose.git.yaml 与 git.sh。

## 1.3 公网 IPv4 旧版说明

手机直接访问 **`https://服务器公网IPv4:3018/`**。无需域名、VPN 或 SSH 隧道。首次启动时填写华为云控制台显示的公网 IPv4 地址，脚本会保存在本机的 `.env`。以下命令在解压后的 `tsp-huawei-ip` 目录执行。项目根目录的 docker-compose.yml 用于完整版。

云端运行独立 H5、最多 5 只 A 股的持仓维护、后台监控、预警演练和研究摘要导入。全市场选股、因子分析、回测继续在电脑完成。部署包未包含桌面数据、登录状态或真实密钥。

## 1. 放行两个 TCP 入站端口

在华为云 Flexus L [实例安全组](https://support.huaweicloud.com/usermanual-flexusl/security_admin_0004.html)添加以下规则，检查主机防火墙和其他服务是否占用端口。不要停用防火墙。SSH 仍只对可信管理来源开放。

| 端口 | 来源 | 用途 |
|---|---|---|
| TCP 3018 | 建议限定手机出口 IP 或可信网段。手机切换网络后需要更新来源。若使用 0.0.0.0/0，任何人均可访问登录页 | 手机 H5 和 API，仅 HTTPS |
| TCP 80 | 0.0.0.0/0 | 仅供签发和自动续期时的 HTTP-01 验证，普通请求返回 404 |

无需开放 443 入站。网关会通过出站 HTTPS 申请 [Let's Encrypt 短期 IP 证书](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability/)。证书有效期约六天，续期依赖公网可达的 [TCP 80](https://letsencrypt.org/docs/challenge-types/)，请持续放行。若云平台或上游阻断 80，此方案无法签发或续期。应用服务只在容器网络内可见。

## 2. 上传并启动

服务器需要 Linux x86_64、可用的 Docker Engine 和支持 `docker compose up --wait` 的 Compose 插件。执行 `uname -m`、`docker version` 和 `docker compose version` 确认。两种部署包选一份，附带同名 .sha256 文件。

| 情况 | 上传文件 |
|---|---|
| 首次安装 | `tsp-huawei-1.3.0-ip-linux-amd64.tar.gz`，包含两个镜像 |
| 已加载上一版两个镜像 | `tsp-huawei-1.3.0-ip-config.tar.gz`，仅配置。可先用 `docker image inspect tsp-portfolio:1.3.0 tsp-huawei-caddy:1.3.0` 确认 |

在电脑 PowerShell 上传到服务器家目录。把账号和公网地址换成实际值，使用小包时修改文件名。

```powershell
Set-Location D:\personal\tick-stock-panel\build
$pkg = 'tsp-huawei-1.3.0-ip-linux-amd64.tar.gz'
scp $pkg "$pkg.sha256" 用户名@服务器公网IP:~/
```

首次安装在服务器执行以下命令，把最后的 `服务器公网IPv4` 换成纯数字和点组成的地址。解压前确认家目录没有同名部署目录。已有旧实例时先看下一段。

```sh
cd ~
pkg=tsp-huawei-1.3.0-ip-linux-amd64.tar.gz
sha256sum -c "$pkg.sha256" &&
  tar -xzf "$pkg" &&
  cd tsp-huawei-ip &&
  sh start.sh 服务器公网IPv4
```

**从上一版迁移**。两版使用相同的 Compose 项目名和数据卷，启动新版会更新之前的实例。先备份旧版 .env 和数据卷，使用小包时将上述 pkg 换为 `tsp-huawei-1.3.0-ip-config.tar.gz`。解压进入新目录后，在首次 `sh start.sh` 之前执行 `cp -n ../tsp-huawei/.env .env` 保留原密码、行情密钥和推送设置。若旧目录在其他位置，请调整路径。不要复制旧版 compose.override.yaml。不要并行运行旧版。

## 3. 手机登录

```sh
docker compose ps
docker compose logs --tail=40 gateway
grep '^AUTH_PASSWORD=' .env
```

首次签发可能需要等待。看到网关成功取得证书后，用手机流量访问启动脚本打印的 HTTPS 地址。最后一条命令只在自己的终端执行，切勿分享输出。旧实例沿用已有登录密码。

- **证书异常**。暂停登录，不要忽略浏览器警告。核对 IP、系统时间、80 入站和网关日志。服务器 IP 改变后执行 `sh start.sh 新公网IPv4`。
- **无法访问**。检查 3018 入站来源、服务日志和端口占用情况。若 3018 已占用，修改 .env 中的 TSP_PORT，再执行 `sh start.sh`，同步调整安全组和手机网址。80 端口保持不变。
- **以后使用域名**。填写 `TSP_DOMAIN`，清空 `TSP_PUBLIC_IP`，设置 `TSP_PORT=443`。放行 443 并收紧原 3018 后，执行 `cp -n compose.https.yaml compose.override.yaml` 和 `docker compose up -d --wait`。此后使用 Compose 管理域名模式，start.sh 专供 IP 模式。

## 4. 行情、提醒和日常管理

- 登录后先试「预警演练」。在电脑的「盘后研究」点「导出到手机」，将完整 JSON 传到自己的手机，再在 H5 的「盘后研究」点「导入摘要」。支持 32 KiB 以内的完整摘要。项目里的研究统计快照与导入格式不同。
- 在服务器编辑 `.env`，保留单用户独立密码，不要复制桌面 .env。首次启动自动生成随机初始密码，文件权限为 600。认证信息会持久化，之后修改 AUTH_PASSWORD 不会重置已设置的密码。密钥和含密码的配置输出都应保密。
- 在 H5 登记持仓。含公开行情适配器的构建可选 `TSP_RISK_PROVIDER=public`，通过新浪快照和腾讯不复权日线核验持仓，只请求登记代码。默认 Compose 的 `auto` 在配置了 `FUYAO_API_KEY` 时选择扶摇，否则选择公开源。指定 `fuyao` 需要密钥。旧版 1.3.0 镜像需要升级代码才能识别此选项。公开接口可能延迟、限流或不覆盖部分标的，尤其是北交所日线。无完整历史或无法核验报价时暂停对应信号。云端不进行全市场轮询或历史分钟同步。
- 默认只在页面记录事件。外部推送可选 `TSP_RISK_NOTIFY=wecom` 或 `feishu`，同时填写 `TSP_RISK_WEBHOOK`，飞书签名按需设置 `TSP_RISK_FEISHU_SECRET`。含特殊字符的值使用单引号。
- 修改配置后执行 `docker compose up -d --wait`，再检查行情时间、提醒状态与真实收件结果。容器健康只表示 Web 服务有响应，不能证明行情和推送工作正常。

```sh
docker compose ps
docker compose logs --tail=50 risk
docker stats --no-stream
docker compose stop
docker compose up -d --wait
```

- 风控服务使用单进程，上限 1 核、768 MiB，HTTPS 代理上限 0.5 核、192 MiB。日志按大小轮转。页面在根路径 `/`，健康检查在 `/health`。
- 默认项目名为 `tsp-huawei`。命名卷 `tsp-huawei_risk_data` 挂载到 `/app/data`，保存认证、持仓、事件和研究摘要。重建时请保持项目名和卷名一致。**不要执行 docker compose down -v**。升级前备份数据和 .env，备份包含敏感信息。

## 5. 开发机重新打包

从项目根目录执行。需要 Python 3.11+、Docker Desktop Linux 容器模式或 Linux Docker。脚本只使用允许的构建输入，按 backend/uv.lock 里的版本和哈希校验 Python 轮子。去掉 `--cn` 可使用官方依赖源。打包前请先归档 build 里已有的同名发布包和校验文件。

```powershell
.\backend\.venv\Scripts\python.exe deploy/huawei/build.py --cn
docker pull --platform linux/amd64 caddy:2-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
docker image tag caddy:2-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 tsp-huawei-caddy:1.3.0
.\backend\.venv\Scripts\python.exe deploy/huawei/bundle.py
```
