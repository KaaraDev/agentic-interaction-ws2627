"""Calendar agent: a model that answers questions by calling tools in a loop.

Module overview (details in README.md, tool facts in TOOLS.md):
    __main__   command line entry point: run, print, report, log the end, exit code
    config     settings from the environment / .env
    agent      the agent loop (one model call per step)
    llm        HTTP client for the OpenAI-compatible endpoint, retries
    tools/     tool registry and the four tools (get_calendar_day, get_weather, get_connections,
               create_appointment)
    approval   which tools are irreversible, and the approval step of the two conditions
               (CONDITION=preview / direct)
    policies   what to do when the token limit is reached (ask the user / wait)
    guards     checks on the model's answer before it is accepted
    prompts    all texts sent to the model
    log        JSONL run log
    errors     exceptions and exit codes

One run: __main__ builds Config, RunLog, ApprovalGate and Agent. Agent.run() calls the model, runs
the tools it asks for through the ToolRegistry (an irreversible one only if the gate lets it), checks
the final answer with the guards and returns it; __main__ prints it and writes the closing log event.
"""
