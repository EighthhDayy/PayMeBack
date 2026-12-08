# 下一件：Oracle Cloud ARM64 生产部署

本文对应独立的 `compose.prod.yaml`。开发版 `compose.yaml`、真实 `.env`、原有模型名称和旧迁移保持不变。以下云端步骤仅在实例创建、DNS 和公网端口操作得到你明确授权后执行；本次没有替你创建或修改任何云资源。

## 1. 配置与体验方式

生产服务包括 Nginx、FastAPI、PostgreSQL 18 / pgvector 0.8.6、Redis、一个 documents RQ Worker、一个轻量 PDF 清理进程，以及一次性的初始化和迁移服务。

默认行为：

- 访客使用现有演示模式，不产生模型费用。注册登录后可管理自己的真实任务。
- 付费 AI 只对 `AI_ALLOWED_USER_IDS` 中的账号开放，默认空列表，即无人能消耗额度。无共享演示账号或公开 JWT。
- Qwen 推理服务关闭，接口保留并明确返回未配置；前端默认任务助手，Qwen 显示“暂未部署”。本地有配置时仍可使用 Qwen。
- API、数据库和 Redis 没有宿主机发布端口；Web 默认只绑定本机回环地址。HTTP 初始配置只处理证书验证与健康检查，其余返回 503，避免通过明文 HTTP 接收密码。
- PostgreSQL/Redis/PDF 使用生产专属卷；不能与开发环境的卷混用。API 和 Worker 共用私有 PDF 卷，Nginx 不读取原件。
- JWT Secret、数据库密码和 OpenAI Key 只通过服务端运行环境传入，前端构建不接收这些值。数据库管理员密码仅传给数据库和迁移服务，API/Worker 用单独的普通数据库角色。

Oracle 当前 Always Free A1 的规划基准为 2 OCPU / 12 GB，系统盘和块存储总计 200 GB；创建前以账户实际配额和费用预览为准。免费库存和闲置回收会影响可用性。[Oracle 官方条件](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

## 2. 本地开发兼容与新增迁移

本次增加了可空的 `documents.storage_key` 和 `stored_file_deletions` 清理回执表，新迁移为 `82c9d170e6af`。旧文档仍能使用原有块、名称和页码；此前被 Worker 删除的 PDF 原件无法凭空恢复。

**本地后端使用新代码前，也需要应用这个增量迁移。** 本次自动测试只迁移临时测试库，没有修改你的业务数据库。请在原来的 WSL 项目终端执行：

```bash
cd /mnt/c/Users/niu19/projects/ai-task-manager
uv run alembic -c src/ai_task_manager/alembic.ini upgrade head
```

随后重启 API 和 Worker，让两者使用同一版本。开发环境不启用生产账号白名单或额度限制，也继续按旧行为删除成功索引的临时 PDF；只有生产或显式 `RETAIN_UPLOADED_PDFS=true` 才留存原件。不要在生产 Compose 下运行开发测试。

## 3. 准备发布包，保留本地未提交功能

当前本地 main 与记录的 origin/main 有分叉，并有未提交的核心功能。不要在服务器直接克隆旧的远端 main 当作当前版本，也不要自动 git pull 合并历史。

在本地项目中运行：

```bash
python3 deploy/scripts/package-release.py --version 2026.11.11-1 --output ./releases
```

Windows PowerShell 可将 `python3` 换成可用的 Python 3.13 路径或使用 `uv run python`。打包器使用明确的文件清单，包含未提交的会话和部署代码，但排除真实 .env、PDF、数据库数据、依赖目录、缓存和实验模块。输出 tar.gz、校验文件和包内 `RELEASE_MANIFEST.json`，清单记录每个文件的哈希；Git 提交号只作为参考，不冒充包含全部改动的提交版本。

传输前检查包清单。服务器目录建议：

```text
/opt/next-item/
  releases/2026.11.11-1/  # 每个版本单独目录，便于回退
  shared/.env.prod       # 独立配置，不放入源码包
  shared/acme/           # 证书验证文件
  backups/               # 私有备份，须另存一份到服务器外
```

上传只包含源码发布包，不上传本地 `.env`、数据库卷或现有测试 PDF。是否迁入个人数据另行决定，不默认向公开网站迁入本地资料。

## 4. Ubuntu ARM64 安装（待云操作授权）

建议一台 Ubuntu 24.04 ARM64 A1，2 OCPU / 12 GB、80 GB 系统盘。公网配置前，先核对 Always Free 资格、剩余额度与当前区域库存；不依赖试用赠金，不自动升级计费账户。

实例由你创建后，使用 SSH 密钥连接。管理端口只允许你的管理 IP。安装脚本只安装 Docker Engine、Compose、Certbot 等工具，不开防火墙、不改 OCI 网络规则：

```bash
sudo bash deploy/scripts/install-ubuntu.sh
```

该脚本针对新 Ubuntu 24.04 ARM64。如果已有 Docker 或其他容器服务，先检查冲突包，不盲目重装。[Docker 官方 Ubuntu 安装说明](https://docs.docker.com/engine/install/ubuntu/)

将经过校验的发布包解压到新版本目录。在该目录创建 `.env.prod` 到共享配置的符号链接；真实配置应仅由管理员读取：

```bash
sudo cp .env.prod.example /opt/next-item/shared/.env.prod
sudo chmod 600 /opt/next-item/shared/.env.prod
sudo ln -s /opt/next-item/shared/.env.prod .env.prod
```

初次运行才复制模板。后续更新复用共享配置，不能覆盖真实配置。实际执行时保证版本目录和脚本路径正确，并以具备 Docker 权限的管理员运行部署脚本。

编辑共享配置：

- `DB_PASSWORD`、`DB_ADMIN_PASSWORD`、`SECRET_KEY` 各使用不同的强随机值，至少 32 字符。可以分别执行 `openssl rand -hex 32`，不要把结果粘贴到聊天、Git 或截图。
- 填入专门用于本项目的服务端 `OPENAI_API_KEY`。
- `DB_USER` 是应用普通角色，`DB_ADMIN_USER` 是迁移管理员，名称必须不同。
- 设置真实 `DOMAIN` 和本次 `APP_VERSION`。留空 `AI_ALLOWED_USER_IDS`。
- 先保留 `HTTP_BIND=127.0.0.1`、`NGINX_CONFIG=http.conf`。使用模板的标准 `ACME_WEBROOT` 与 `LETSENCRYPT_DIR`，HTTPS 脚本会检查这两个值。

不要 `source .env.prod`，也不要打印 `docker compose config` 的完整展开内容；其中含有凭证。配置检查使用 `config --quiet`。

## 5. 构建、初始化与启动

在版本目录执行：

```bash
sudo bash deploy/scripts/start.sh
```

脚本先解析配置、构建镜像，启动数据库和 Redis；初始化 PDF 卷权限；使用管理员身份幂等启用 vector、创建/更新普通角色并执行完整 Alembic 迁移；成功后启动 API、Worker、清理服务和 Web。迁移失败会停止部署。脚本支持重复执行，**不会删除卷、重置数据库或合并 Git**。

API 普通角色可查询和修改业务数据、使用必要序列，但不能创建表或修改迁移版本表。迁移凭证不在 API 的环境中。

查看状态和日志：

```bash
sudo docker compose --env-file .env.prod -f compose.prod.yaml ps
sudo docker compose --env-file .env.prod -f compose.prod.yaml logs --tail=100 api worker web
sudo docker compose --env-file .env.prod -f compose.prod.yaml exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready').status)"
```

`/health/live` 表示 API 进程存活；`/health/ready` 检查数据库和 Redis，不发模型请求。Worker 健康检查验证带 TTL 的 RQ 注册心跳。Docker 的 unhealthy 标记本身不会触发 restart，须监控并排查；自动重启策略只处理进程退出。

初始 HTTP 返回 503 是设计行为，不能把它误判为 FastAPI 故障。Web 健康探针访问 `/healthz`。实际容器构建和 OCR 仍需在目标 ARM64 环境验证。

## 6. 域名与 HTTPS（待明确授权后）

得到你确认后，再设置域名 DNS，配置 OCI 网络规则和主机防火墙开放 TCP 80/443，并将 `HTTP_BIND` 改为 `0.0.0.0`。不要开放 8000、5432 或 6379。Docker 的发布端口可能绕过简单 UFW 规则，因此同时依靠 OCI 规则及本配置“不发布内部端口”的设计。

先让 HTTP 的 ACME 验证入口可达：

```bash
sudo docker compose --env-file .env.prod -f compose.prod.yaml up -d --force-recreate web
sudo bash deploy/scripts/enable-https.sh your-certificate-contact@example.com
```

脚本读取配置中的域名、生成 Nginx HTTPS 配置，通过 Certbot webroot 方式申请名为 `next-item` 的证书；成功后切换 `NGINX_CONFIG=https.conf` 并重建 Web。不会自动修改 DNS 或公网绑定。已切换 HTTPS 的再次续期不再运行此脚本，使用 Certbot 的续期机制。[Certbot 官方说明](https://certbot.eff.org/instructions?os=pip&ws=nginx)

安装 Certbot 续期部署钩子，使每次更新证书后重载 Nginx。将下面文件写入 `/etc/letsencrypt/renewal-hooks/deploy/next-item`，并赋予管理员执行权限：

```bash
#!/usr/bin/env bash
set -euo pipefail
container=$(docker ps --filter label=com.docker.compose.project=next-item-production --filter label=com.docker.compose.service=web --format '{{.ID}}')
test -n "$container"
docker exec "$container" nginx -t
docker exec "$container" nginx -s reload
```

检查 `systemctl status certbot.timer`，并运行 `sudo certbot renew --dry-run` 验证续期。钩子必须由 root 管理，不能允许 Web 用户修改。另设外部证书过期监测。

Nginx 保留 `/api` 前缀代理行为、SPA 回退、上传限制、安全头和长请求超时。API 路由错误不会回退为 index.html。证书和密钥只挂载给 Web，不包含在镜像或发布包中。

## 7. AI 授权、额度与费用控制

注册后，登录账号通过 `/api/me` 获取自己的数字 ID。由管理员在共享配置中设置，例如 `AI_ALLOWED_USER_IDS=1,3`。这只是示例，不应未经核实就授权这些 ID。然后重新创建 API/Worker：

```bash
sudo docker compose --env-file .env.prod -f compose.prod.yaml up -d --force-recreate api
sudo docker compose --env-file .env.prod -f compose.prod.yaml up -d --force-recreate worker maintenance web
```

Web 重建会重新解析 API 容器地址。撤销授权同样操作；关闭 `AI_ENABLED` 可以全局停止新付费操作。数据库里的任务、文档和会话不会因此删除。

默认按实际 SDK 调用计数：每用户每日 40 次、全站每日 200 次、每用户每分钟 10 次、全站同时 3 次，输出上限每次 800 Token；文档处理每用户每日 5 次、全站每日 20 次。可按需要调低。

一次 Agent 请求可能包含多次模型调用与标题生成；RAG 包含查询 Embedding 与回答；这些都独立计数。后台 Worker 的 Embedding 也重新校验账号授权和调用额度。生产禁用 SDK 隐式重试，错误请求也保守计数，避免并发退款导致超额。Agent 已缓存的同一 request_id 回放不再次调用模型或扣额度。全局并发租约包含流式响应的读取期，进程被杀后会自动过期。

Redis 持久化计数；Redis 不可用时付费操作关闭，普通任务 CRUD 继续。不要清空 Redis 或用恢复旧计数的方式“重置额度”。每日窗口使用 UTC。请求数和输出 Token 上限仍不等于精确美元预算；输入、Embedding、外部计费和异常恢复都需考虑，不承诺零费用或精确金额硬上限。

文档在排队前检查上传额度和队列长度；同时有严格的每日总量上限。队列长度检查是过载保护，不是跨入口的严格排队锁；并发入队可能短暂超过该长度。上传或处理失败也会消耗已预留的上传次数。原件只能通过服务器生成的随机键保存，不能由用户指定存储路径。

## 8. PDF 留存与清理

生产 Worker 成功索引后保留原 PDF，文档记录关联 `storage_key`。删除文档或替换同源文档时，在同一数据库事务中记录旧文件的删除回执；清理服务每 5 分钟重试，验证没有存活引用后再删除原件。I/O 失败不会把已删除文档错误恢复，也不会丢掉清理回执。

失败上传/失败处理的文件暂时保留用于排查和重试，可能形成没有文档引用的原件。不要直接删除上传目录：应先暂停新上传和 Worker，对照数据库 `documents.storage_key`、删除回执及 Redis 队列/失败任务核对文件，再清理确认过期的孤立文件。本次没有自动删除未知孤立文件，避免误删尚在处理的 PDF；应定期检查卷使用量。

## 9. 备份与恢复

部署更新之前备份；日常建议低访问时段每日一次。备份短暂停止 Web、API、Worker 和清理服务，保留数据库/文件/队列的一致状态，因此有维护窗口。Worker 允许最多 620 秒优雅结束，不强行截断正在运行的 PDF 处理。

```bash
sudo bash deploy/scripts/backup.sh
```

输出私有目录，包含 `database.dump`、PDF 压缩包、停止 Redis 后归档的完整数据目录、镜像引用和校验文件；不会删除任何卷。运行 PDF 归档的一次性容器使用 root 和读取权限，日常 API/Worker 仍为非 root。

备份含私人内容和队列数据，必须加密后复制到本地或其他独立存储。服务器内可保留最近 7 份日备份，独立位置保留 4 份周备份；定期检查存储占用，人工确认后轮换，不让备份填满磁盘。JWT/OpenAI/数据库密钥另行安全保存，不混入公开源码包。

先在新数据库和新目录演练恢复：

```bash
sudo bash deploy/scripts/restore-test.sh /opt/next-item/backups/时间戳 next_item_restore_20261111
```

脚本校验备份，创建**全新且名称受限**的数据库并恢复 SQL，再将 PDF 提取到新目录；拒绝已存在的数据库，不覆盖生产 PDF，不恢复覆盖 Redis，也不自动切换线上流量。失败时保留隔离恢复结果供检查，不自动执行破坏性清理。

真实灾难恢复应在维护窗口执行：先令 `AI_ENABLED=false`；确认还原版本清单；将 PDF 复制到全新的专属卷并调整 `PDF_VOLUME_NAME`，新卷目录应由 UID/GID 10001 拥有、目录权限 700、原件权限 600；必要时将 Redis 备份恢复到全新的 Redis 卷，并配置 `REDIS_VOLUME_NAME`，而非覆盖运行中的文件；核对 RQ 待处理/失败任务，避免重新执行已完成任务；切换到恢复数据库后运行 bootstrap 重新授予应用角色权限，验收后才恢复流量和 AI 授权。

复制到恢复卷时，只允许操作先核实为空、且使用新名称的卷，不能对原生产卷进行覆盖。Redis 归档应恢复完整目录，包括 AOF 子目录，而非仅复制一个旧版 appendonly.aof 文件。若在 AI 关闭时启动 Worker，待处理任务会被安全拒绝并保留 PDF；检查后再决定是否重新入队。先确认数据库、文件、队列三者一致，不能只恢复 SQL 就宣称恢复成功。涉及真实环境的切换需另行确认。

## 10. 更新与回退

先在当前版本目录备份，再上传、校验并解压新版本；新目录链接同一份共享 `.env.prod`，设置新的 `APP_VERSION`，执行：

```bash
sudo bash deploy/scripts/update.sh
```

更新会构建新镜像、重复执行初始化/迁移并替换服务。保存上一版本源码包与镜像；本次新增迁移是增量字段和清理表，旧程序可以忽略，但将来的迁移不一定支持直接回退应用。需要数据恢复时用隔离恢复方案，不自动 `alembic downgrade`。

基础镜像 Python/uv、PostgreSQL、Redis、Node 已按本次核实的多架构 digest 固定；Nginx 使用明确版本标签，正式上线前还须补齐镜像 digest。之后定期审查安全补丁并重新构建，固定版本不等于永久安全。不要把 `docker compose down -v`、`docker system prune --volumes` 或强推 Git 写进更新流程。

## 11. 验证命令与上线验收

本地开发测试使用独立的 `ai_task_manager_test*` 数据库；额度测试使用 Redis DB 15 内随机命名的键，只清理自己创建的键，不 flush 数据库。CI 已增加 Redis 测试服务。测试会创建并清理临时数据库/测试角色，不能用生产普通角色运行，也不能指向业务数据库执行。

```bash
uv run pytest
cd frontend
npm ci
npm run typecheck
npm run build
```

生产配置语法检查必须显式选择生产文件：

```bash
docker compose --env-file .env.prod -f compose.prod.yaml config --quiet
```

正式上线后按顺序验证：HTTPS 和续期；注册响应不含哈希；登录和任务 CRUD；未授权 AI 被拒；已授权账号完成“创建吃饭和看电视 → 我吃完饭了 → 下一件做什么”；刷新恢复会话；相同 request_id 重试不重复执行；PDF 入队与 Worker 处理；真实 RAG 回答、引用片段和页码；跨用户任务/会话/文档隔离；容器重启后数据库和原件仍在；SPA 刷新不 404；Qwen 未部署不会影响任务助手与 RAG。

还需从国内及海外分别检查访问速度，确认目标区域可访问模型服务。页面现在使用系统字体回退，首屏不再依赖 Google Fonts。

本地通过的测试不替代目标 ARM64 容器运行验证。当前工具环境无法访问 Docker Desktop 引擎，也不能运行 Git Bash；已经能做的是原生 Python/PostgreSQL/Redis 测试、前端构建、Compose 配置解析、镜像架构与锁文件检查、发布包和 Shell 静态解析。容器启动、Nginx 实际配置加载、OCR、备份/恢复脚本在 Linux 的实际执行、真实 HTTPS 与云端模型流程均在阶段 4/5 补验。
