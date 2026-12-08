from uuid import uuid4

from sqlalchemy import select, func

from ai_task_manager.database import get_db
from ai_task_manager.models import User, Task
from ai_task_manager.llm import create_task_tool


# 换成你本地数据库里真实存在的测试用户 ID
TEST_USER_ID = 8

# 每次运行脚本产生一个新 key
# 但本轮三次调用复用同一个 key
key = f"idem-test-{uuid4().hex}"

db_generator = get_db()
db = next(db_generator)

try:
    current_user = db.get(User, TEST_USER_ID)
    assert current_user is not None, "Test user not found"

    # 第一次：正常创建
    first = create_task_tool(
        title="Learn Idempotency",
        operation_key=key,
        current_user=current_user,
        db=db,
    )

    # 第二次：完全相同的操作
    second = create_task_tool(
        title="Learn Idempotency",
        operation_key=key,
        current_user=current_user,
        db=db,
    )

    # 第三次：相同 key，但不同 title
    third = create_task_tool(
        title="Learn PostgreSQL",
        operation_key=key,
        current_user=current_user,
        db=db,
    )

    # 查询数据库中这个 key 对应多少条任务
    count = db.scalar(
        select(func.count())
        .select_from(Task)
        .where(
            Task.user_id == TEST_USER_ID,
            Task.creation_key == key,
        )
    )

    print("KEY:", key)
    print("FIRST:", first)
    print("SECOND:", second)
    print("THIRD:", third)
    print("DATABASE COUNT:", count)

    # 验证预期结果
    assert first["replayed"] is False
    assert second["replayed"] is True
    assert first["id"] == second["id"]
    assert third["status"] == "idempotency_conflict"
    assert count == 1

    print("ALL TESTS PASSED")

finally:
    db_generator.close()
