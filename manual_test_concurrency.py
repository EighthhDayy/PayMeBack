from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from sqlalchemy import select, func

from ai_task_manager.database import get_db
from ai_task_manager.models import User, Task
from ai_task_manager.llm import create_task_tool


TEST_USER_ID = 8
WORKERS = 2

key = f"force-race-{uuid4().hex}"

# 六个线程到齐后，一起开始创建任务
barrier = Barrier(WORKERS)


def worker(_):
    # 每个线程独立获取 Session
    db_generator = get_db()
    db = next(db_generator)

    try:
        current_user = db.get(User, TEST_USER_ID)
        assert current_user is not None

        barrier.wait(timeout=15)

        return create_task_tool(
            title="Learn Concurrency",
            operation_key=key,
            current_user=current_user,
            db=db,
        )

    finally:
        db_generator.close()


# 同时提交六个创建请求
with ThreadPoolExecutor(max_workers=WORKERS) as executor:
    results = list(executor.map(worker, range(WORKERS)))


# 最后检查真实数据库
db_generator = get_db()
db = next(db_generator)

try:
    count = db.scalar(
        select(func.count())
        .select_from(Task)
        .where(
            Task.user_id == TEST_USER_ID,
            Task.creation_key == key,
        )
    )
finally:
    db_generator.close()


print("RESULTS:")
for result in results:
    print(result)

print("DATABASE COUNT:", count)

# 六个请求都应该得到成功结果
assert all(r["status"] == "created" for r in results)

# 六个请求应当指向同一条任务
assert len({r["id"] for r in results}) == 1

# 只有一个请求真正创建，其他五个复用
assert sum(r["replayed"] is False for r in results) == 1

# 数据库只保留一条记录
assert count == 1

print("CONCURRENCY TEST PASSED")
