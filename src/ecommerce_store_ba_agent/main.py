from asyncio import Event

from azure.ai.agentserver.responses import (
    CreateResponse,
    ResponseContext,
    ResponsesAgentServerHost,
    TextResponse,
)

app = ResponsesAgentServerHost(configure_observability=None)


@app.response_handler
async def respond(request: CreateResponse, context: ResponseContext, _cancelled: Event) -> TextResponse:
    return TextResponse(context, request, text="BA agent runtime is ready.")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8088)
