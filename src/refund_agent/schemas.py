from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# Pydantic Schema。Pydantic = 用 Python 类来定义数据结构，并自动校验数据是否符合要求。
class TaskCreate(BaseModel):   # 规定：API 接收到的数据，应该长什么样
    title: str = Field(min_length=1, max_length=160)
    completed: bool = False
    description: str | None = Field(default=None, max_length=4000)


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    completed: bool | None = None
    description: str | None = Field(default=None, max_length=4000)


class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=6, max_length=256)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=6, max_length=256)

class UserResponse(BaseModel):
    id: int
    username: str

    model_config = ConfigDict(from_attributes=True)  # 你拿到的数据不一定是 dict，也可能是一个 ORM 对象，请允许通过“属性”读取字段。

class TaskResponse(BaseModel):
    id: int
    title: str
    completed: bool
    user_id: int
    description: str | None

    model_config = ConfigDict(from_attributes=True)

class ImproveTaskRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)

class ImproveTaskResponse(BaseModel):
    improved_title: str

class ImprovedTask(BaseModel):
    improved_title: str = Field(        # 做格式的验证
        min_length = 1,
        max_length = 120
    )

class StreamAIRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=1000)


class AgentRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=8000)
    request_id: UUID
    conversation_id: UUID | None = None


class AgentResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    answer: str
    conversation_id: UUID
    request_id: UUID
    tool_events: list[dict]
    status: str = "completed"
    replayed: bool = False
    run_id: UUID | None = None
    pending_approvals: list[dict] = Field(default_factory=list)
    last_error: dict | None = None


class AgentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_id: UUID
    approve: bool = Field(strict=True)


class AgentConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class AgentMessageResponse(BaseModel):
    id: int
    request_id: UUID
    role: str
    content: str
    tool_events: list[dict]
    status: str | None
    created_at: datetime


class AgentMessagePage(BaseModel):
    conversation: AgentConversationSummary
    messages: list[AgentMessageResponse]
    has_more: bool
    next_before_id: int | None


class AskDocsRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class RagSource(BaseModel):
    chunk_id: str
    source_id: str
    filename: str | None
    page_number: int | None
    text: str


class AskDocsResponse(BaseModel):
    answer:str
    retrieved_chunk_ids: list[str]
    sources: list[RagSource]


class IndexDocumentRequest(BaseModel):
    source_id: str = Field(min_length=1, max_length=100) # 拦截空字符串
    text: str = Field(min_length=1, max_length=100_000)


class IndexDocumentResponse(BaseModel):
    source_id: str
    chunk_count: int


class DocumentSummary(IndexDocumentResponse):
    id: int
    filename: str | None
    indexed_at: datetime | None


# Qwen问题及回答的schema
class TransformerQuestion(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=400)


class ModelAnswer(BaseModel):
    answer: str
    model: str

class TransformerAnswer(ModelAnswer):
    source_url: str
