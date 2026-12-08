"""Print the actual registry size and conservative context cost; no model calls."""
from ai_task_manager.tool_schemas import tools
from ai_task_manager.agent_context import token_estimate

if __name__ == "__main__":
    print(f"Registered tools: {len(tools)}; conservative definition tokens: {token_estimate(tools)}")
