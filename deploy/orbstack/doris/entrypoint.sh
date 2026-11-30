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

# FE 堆压到 512m（同时覆盖 -Xms8192m）
# 2560M 容器内 FE 768m + BE 1300m 的已知内存加上 BE 未计入 mem_limit 的分配
# 会在反复 TRUNCATE 灌库后触顶 cgroup（MemAvailable < 128MB），导致 Doris 拒绝 Load。
sed -i -E 's/-Xmx[0-9]+[mMgG]/-Xmx512m/g; s/-Xms[0-9]+[mMgG]/-Xms512m/g' "$FE_CONF"

# BE 内存上限与小数据优化
grep -qE '^[[:space:]]*mem_limit[[:space:]]*=' "$BE_CONF" \
  || echo 'mem_limit = 1300M' >> "$BE_CONF"
grep -qE '^[[:space:]]*disable_storage_page_cache[[:space:]]*=' "$BE_CONF" \
  || echo 'disable_storage_page_cache = true' >> "$BE_CONF"
# 单副本小数据场景把 compaction 并发降到 1，避免反复 TRUNCATE 灌库后 compaction 内存撑爆 cgroup
grep -qE '^[[:space:]]*compaction_task_num_per_disk[[:space:]]*=' "$BE_CONF" \
  || echo 'compaction_task_num_per_disk = 2' >> "$BE_CONF"

echo "[cambrix] FE heap=$(grep -oE '\-Xmx[0-9]+[mMgG]' "$FE_CONF" | head -1), BE $(grep -E '^(mem_limit|disable_storage_page_cache)' "$BE_CONF" | tr '\n' ' ')"

exec bash /usr/local/bin/entry_point.sh "$@"
