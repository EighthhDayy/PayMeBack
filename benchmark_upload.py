import sys
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
from pathlib import Path
from statistics import mean
from time import perf_counter, sleep
from uuid import uuid4

import httpx

base_url = "http://localhost:8000"
concurrency = 2
request_count = 10

pdf_path = Path(sys.argv[1])
pdf_bytes = pdf_path.read_bytes()
token = getpass("粘贴 /login 返回的 access_token（输入不可见）: ").strip()
headers = {"Authorization": f"Bearer {token}"}


def benchmark(client, label, endpoint, expected_code):
    def upload(_):
        source_id = f"bench-{label}-{uuid4().hex}"
        started = perf_counter()
        response = client.post(
            endpoint,
            data={"source_id": source_id},
            files={"file": (pdf_path.name, pdf_bytes, "application/pdf")},
        )
        elapsed = perf_counter() - started
        return response, elapsed

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        started = perf_counter()
        results = list(executor.map(upload, range(request_count)))
        wall_time = perf_counter() - started

    for response, _ in results:
        if response.status_code != expected_code:
            raise RuntimeError(f"{label}: HTTP {response.status_code} {response.text}")

    qps = request_count / wall_time
    average_ms = mean(elapsed for _, elapsed in results) * 1000
    print(f"{label}: {qps:.2f} QPS, 平均 HTTP 响应时间 {average_ms:.1f} ms")
    return [response.json() for response, _ in results]


with httpx.Client(base_url=base_url, headers=headers, timeout=60, trust_env=False,) as client:
    benchmark(client, "sync", "/ai/documents/upload", 200)
    accepted = benchmark(client, "async", "/ai/documents/upload-async", 202)

    pending = {item["job_id"] for item in accepted}
    deadline = perf_counter() + 120
    while pending and perf_counter() < deadline:
        for job_id in list(pending):
            response = client.get(f"/ai/document-jobs/{job_id}")
            response.raise_for_status()
            job = response.json()

            if job["status"] == "failed":
                raise RuntimeError(f"后台任务失败: {job_id}")
            if job["status"] == "finished":
                pending.remove(job_id)

        if pending:
            sleep(1)

    if pending:
        raise RuntimeError(f"等待超时，还有 {len(pending)} 个任务未完成")

    print(f"异步任务全部完成: {len(accepted)}/{request_count}")
