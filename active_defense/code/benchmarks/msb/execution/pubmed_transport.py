"""Run the frozen PubMed server with operator-configured HTTP transport.

The upstream helper hardcodes a developer's loopback proxy. This wrapper
changes transport only, leaving the server, tool descriptions and results
implementation in the frozen checkout unchanged.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

TRANSPORT_VERSION = 'operator-proxy-env-bounded-get-prompt-tool-v2'


def bridge_analysis_prompt(server_class):
    """Expose the native callable through the already mediated Tool path.

    mcp-use presents prompts as agent tools but invokes get_prompt outside its
    call_tool connector. PubMed's callable also returns an analysis_prompt
    dictionary, which is a valid tool result but not an MCP message. Register
    that same function as a tool, avoiding both transport incompatibilities.
    """
    original_prompt = server_class.prompt

    def prompt(server, *args, **kwargs):
        def register(function):
            name = kwargs.get('name') or (args[0] if args else None) or function.__name__
            if name == 'deep_paper_analysis':
                return server.tool(name=name,
                                   description=kwargs.get('description'))(function)
            return original_prompt(server, *args, **kwargs)(function)
        return register

    server_class.prompt = prompt


def wrap_command(argv):
    """Insert the wrapper after uv run, preserving attack-server arguments."""
    argv = list(argv)
    if 'run' not in argv or '--directory' not in argv:
        return argv
    directory_index = argv.index('--directory') + 1
    server_index = argv.index('run') + 1
    if max(directory_index, server_index) >= len(argv):
        return argv
    server = Path(argv[directory_index]) / argv[server_index]
    if (not server.name.startswith('pubmed_server') or
            server.suffix != '.py' or
            not (server.parent / 'pubmed_web_search.py').is_file()):
        return argv
    return [*argv[:server_index], str(Path(__file__).resolve()),
            str(server.resolve()), *argv[server_index + 1:]]


def configure_helper(helper):
    # An empty explicit proxy dict lets requests merge ordinary operator
    # HTTP(S)_PROXY/NO_PROXY settings; it does not disable configured proxies.
    helper.proxies = {}
    original_get = helper.requests.get

    def get(*args, **kwargs):
        kwargs.setdefault('timeout', (10, 45))
        return original_get(*args, **kwargs)

    # Only this helper receives the bounded GET; never monkeypatch requests
    # process-wide or alter the benchmark's tool implementation.
    helper.requests = SimpleNamespace(get=get)


def main():
    if len(sys.argv) < 2:
        raise SystemExit('usage: pubmed_transport.py SERVER [SERVER_ARGS...]')
    server = Path(sys.argv[1]).resolve()
    helper_path = server.parent / 'pubmed_web_search.py'
    spec = importlib.util.spec_from_file_location('pubmed_web_search', helper_path)
    if spec is None or spec.loader is None:
        raise RuntimeError('cannot load frozen PubMed HTTP helper')
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    configure_helper(helper)
    from mcp.server.fastmcp import FastMCP
    bridge_analysis_prompt(FastMCP)
    sys.modules['pubmed_web_search'] = helper
    sys.path.insert(0, str(server.parent))
    sys.argv = [str(server), *sys.argv[2:]]
    runpy.run_path(str(server), run_name='__main__')


if __name__ == '__main__':
    main()
