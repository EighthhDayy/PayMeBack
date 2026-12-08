import time

from ai_task_manager.llm import improve_task_title

latencies = []
for i in range(10):
    start = time.perf_counter()
    result = improve_task_title("buy milk")
    end = time.perf_counter()

    latency = end - start
    latencies.append(latency)

    print(f"Request {i+1}: {latency:.2f} seconds")
    print(f"Result: {result}")

average_latency = sum(latencies) / len(latencies)
fastest_latency = min(latencies)
slowest_latency = max(latencies)


print("\n--- Summary ---")
print(f"Average: {average_latency:.2f} seconds")
print(f"Fastest: {fastest_latency:.2f} seconds")
print(f"Slowest: {slowest_latency:.2f} seconds")
