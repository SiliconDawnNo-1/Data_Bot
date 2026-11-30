#!/bin/bash
# CambriX Doris all-in-one 启动前资源注入（幂等）
# 镜像默认 FE JVM -Xmx8192m / BE 无 mem_limit，在 2.5G 容器内会被 OOM 杀掉。
set -euo pipefail

FE_CONF=/opt/apache-doris/fe/conf/fe.conf
BE_CONF=/opt/apache-doris/be/conf/be.conf

# Doris BE 硬性要求：vm.max_map_count >= 2000000（容器内全局内核参数，仅本地开发）
sysctl -w vm.max_map_count=2000000 >/dev/null 2>&1 || true

# FE 通告地址固定到 Compose 静态子网，避免容器重建后 IP 漂移导致 FE 元数据失配（卡 UNKNOWN）
grep -qE '^[[:space:]]*priority_networks[[:space:]]*=' "$FE_CONF" \
  || echo 'priority_networks = 172.28.0.0/16' >> "$FE_CONF"

# FE 堆压到 768m（同时覆盖 -Xms8192m）
sed -i -E 's/-Xmx[0-9]+[mMgG]/-Xmx768m/g; s/-Xms[0-9]+[mMgG]/-Xms768m/g' "$FE_CONF"

# BE 内存上限与小数据优化
grep -qE '^[[:space:]]*mem_limit[[:space:]]*=' "$BE_CONF" \
  || echo 'mem_limit = 1300M' >> "$BE_CONF"
grep -qE '^[[:space:]]*disable_storage_page_cache[[:space:]]*=' "$BE_CONF" \
  || echo 'disable_storage_page_cache = true' >> "$BE_CONF"

echo "[cambrix] FE heap=$(grep -oE '\-Xmx[0-9]+[mMgG]' "$FE_CONF" | head -1), BE $(grep -E '^(mem_limit|disable_storage_page_cache)' "$BE_CONF" | tr '\n' ' ')"

exec bash /usr/local/bin/entry_point.sh "$@"
