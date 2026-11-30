"""CambriX 本地栈连接参数（非阈值类配置）。

与 ``config/*.yaml`` 的分工：
- ``config/*.yaml``   只存业务阈值、SLA、开关（Git 真源，SSOT）；
- 本文件只存“连到哪里”（环境相关），默认值对齐
  ``deploy/orbstack/docker-compose.cambrix.yml``，可被 ``DATABOT_*`` 环境变量覆盖。
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class RuntimeSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DATABOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    profile: str = "local_lite"

    postgres_dsn: str = "postgresql://databot:databot_local_pg@127.0.0.1:15432/databot"

    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_socket_timeout_s: float = 1.0
    redis_socket_connect_timeout_s: float = 1.0

    doris_host: str = "127.0.0.1"
    doris_port: int = 9030
    doris_user: str = "root"
    doris_password: str = ""

    mysql_host: str = "127.0.0.1"
    mysql_port: int = 13306
    mysql_user: str = "databot"
    mysql_password: str = "databot_local_mysql"
    mysql_database: str = "databot_oltp"

    gravitino_url: str = "http://127.0.0.1:8090"
    gravitino_metalake: str = "local_dev_metalake"

    # LLM：模型名/网关的唯一真源在 config/feature_flags.yaml → llm；
    # 这里只放从环境注入的实际值（.env 已 git 忽略）。
    llm_base_url: str = "https://opencode.ai/zen/go/v1"
    llm_model: str = "deepseek-v4.1-flash"
    llm_api_key: str = ""


@lru_cache(maxsize=1)
def runtime_settings() -> RuntimeSettings:
    return RuntimeSettings()


__all__ = ["RuntimeSettings", "runtime_settings"]
