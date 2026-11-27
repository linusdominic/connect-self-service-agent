"""An MCP server that lists the tool contract and forwards calls to a backend.

The contact id is not a tool argument. It arrives as MCP request metadata, set once per
connection by the code that owns the contact, and is merged into the arguments here.
Anything the model put under `contact_id` is discarded first.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import anyio
import anyio.to_thread
import mcp_types as types
import uvicorn
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.shared.memory import MessageStream, create_client_server_memory_streams

from contact_tools.handlers import Result, refused
from contact_tools.specs import TOOL_SPECS

from .backends import ToolBackend

CONTACT_META_KEY = "connect.contactId"
SERVER_NAME = "larkfield-servicing-tools"


def build_gateway(backend: ToolBackend) -> Server[Any]:
    async def list_tools(
        ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(name=name, description=spec["description"], input_schema=spec["input_schema"])
                for name, spec in TOOL_SPECS.items()
            ]
        )

    async def call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
        arguments = dict(params.arguments or {})
        arguments.pop("contact_id", None)
        contact_id = (ctx.meta or {}).get(CONTACT_META_KEY)
        result: Result
        if params.name not in TOOL_SPECS:
            result = refused("unknown_tool", f"No tool named {params.name}.")
        elif not isinstance(contact_id, str) or not contact_id:
            result = refused("unknown_contact", "The connection is not bound to a contact.")
        else:
            arguments["contact_id"] = contact_id
            result = await anyio.to_thread.run_sync(backend.invoke, params.name, arguments)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(result))],
            structured_content=result,
            is_error=result["status"] == "error",
        )

    return Server(SERVER_NAME, version="1", on_list_tools=list_tools, on_call_tool=call_tool)


@asynccontextmanager
async def memory_transport(server: Server[Any]) -> AsyncIterator[MessageStream]:
    """Run the gateway in this process and yield the client side of an in-memory connection."""
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        read_stream, write_stream = server_streams

        async def run() -> None:
            await server.run(read_stream, write_stream, server.create_initialization_options())

        async with anyio.create_task_group() as group:
            group.start_soon(run)
            try:
                yield client_streams
            finally:
                group.cancel_scope.cancel()


@contextmanager
def serve_http(server: Server[Any], *, host: str = "127.0.0.1", port: int = 0) -> Iterator[str]:
    """Serve the gateway over streamable HTTP on loopback. Yields the MCP URL."""
    app = server.streamable_http_app(json_response=True, stateless_http=True, host=host)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((host, port))
    bound_port = listener.getsockname()[1]
    http = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=http.run, kwargs={"sockets": [listener]}, name="mcp-gateway", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not http.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("the local MCP gateway did not start")
        time.sleep(0.02)
    try:
        yield f"http://{host}:{bound_port}/mcp"
    finally:
        http.should_exit = True
        thread.join(timeout=10)
        listener.close()
