from openai import OpenAI
from dotenv import load_dotenv
import time
load_dotenv()

client = OpenAI()

start = time.perf_counter()
first_delta_time = None

stream = client.responses.create(
    model="gpt-5.6-luna",
    input="Write a short paragraph about why learning backend engineering is useful.",
    stream=True,
)

for event in stream:
    if event.type == "response.output_text.delta":
        if first_delta_time == None:
            first_delta_time = time.perf_counter()

        print(event.delta, end="", flush=True)

end = time.perf_counter()

print()

if first_delta_time is not None:
    ttft = first_delta_time - start
    print(f"TTFT: {ttft:.2f} seconds")

total_latency = end - start
print(f"Total latency: {total_latency:.2f} seconds")
