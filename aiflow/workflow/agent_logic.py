from aiflow.workflow.agents.realtime.general_agent import GeneralAgent


def get_starting_agent(agent_input: dict):
    try:
        return GeneralAgent(agent_input)

    except Exception as e:
        print(f"[get_starting_agent] Error: {e}")
        return None