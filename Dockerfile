# syntax=docker/dockerfile:1
# 单用户私密版镜像（ADR-0021）：一个进程 + 一个数据盘。
# 没有注册、没有计费、没有多租户；公网入口只有密码门 + Caddy 反代。
#
#   docker build -t astock-single .
#   docker run --rm -p 127.0.0.1:7861:7861 --env-file .env \
#       -v astock_data:/app/data -v astock_cache:/app/cache astock-single
#   （用命名卷，容器 UID 10001 对 /app/data、/app/cache 有写权限；如果改用宿主
#    bind mount，必须先 chown 10001:10001 宿主目录。）
#
# 生产请用 deploy/docker-compose.yml（app + Caddy）。
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    GRADIO_ANALYTICS_ENABLED=False \
    TZ=Asia/Shanghai \
    ASTOCK_HOST=0.0.0.0

WORKDIR /app

# tzdata：简报/定时推荐用本地时区；curl：容器健康检查与排障
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata curl \
 && rm -rf /var/lib/apt/lists/*

# 先装依赖，改代码不废掉这一层缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# .dockerignore 必须排除 .env / data / cache：真实 key 与持仓不进镜像
COPY . .

# 非 root 运行；data/ 与 cache/ 在镜像里先归 uid 10001 所有，compose 的命名卷会
# 继承这一属主；首次启动的访问密码与 v2 快照都写进 /app/data。
RUN useradd --create-home --uid 10001 astock \
 && mkdir -p /app/cache /app/data \
 && chown -R astock:astock /app
USER astock

EXPOSE 7861

# 开了密码门时 / 返回 401，同样说明进程活着，所以 200/401 都算健康
HEALTHCHECK --interval=60s --timeout=10s --start-period=180s --retries=3 \
  CMD curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:7861/ | grep -Eq "^(200|401)$" || exit 1

CMD ["python", "app.py"]
