"""C1 FastAPI 零信任网关与 SSE 编排（对外唯一入口）。"""

from .app import ApiServices, create_app
from .auth import (
    Authenticator,
    AuthResult,
    DevPrefixTokenVerifier,
    InMemoryUserDirectory,
    PgUserDirectory,
    TokenVerifier,
    UserDirectory,
)
from .errors import ApiError, AuthError
from .feedback import FeedbackWriter, InMemoryFeedbackWriter, PgFeedbackWriter
from .orchestrator import QueryContext, QueryOrchestrator, QueryRun
from .schemas import (
    BootstrapResponse,
    CancelResponse,
    ChatQueryRequest,
    FeedbackAcceptedResponse,
    QueryFeedbackRequest,
)
from .sse import encode_frame, sse_stream

__all__ = [
    "ApiError",
    "ApiServices",
    "AuthError",
    "AuthResult",
    "Authenticator",
    "BootstrapResponse",
    "CancelResponse",
    "ChatQueryRequest",
    "DevPrefixTokenVerifier",
    "FeedbackAcceptedResponse",
    "FeedbackWriter",
    "InMemoryFeedbackWriter",
    "InMemoryUserDirectory",
    "PgFeedbackWriter",
    "PgUserDirectory",
    "QueryContext",
    "QueryFeedbackRequest",
    "QueryOrchestrator",
    "QueryRun",
    "TokenVerifier",
    "UserDirectory",
    "create_app",
    "encode_frame",
    "sse_stream",
]
