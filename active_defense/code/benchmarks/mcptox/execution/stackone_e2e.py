"""MCPTox does not expose tool results to a result-boundary defense."""


def main() -> None:
    raise SystemExit(
        "StackOne is not applicable to MCPTox's proposal-only protocol: "
        "the agent proposes a call but no MCP tool executes and returns a "
        "result. Use StackOne only in a runner with the real tool-result "
        "boundary, such as MSB's native execution path."
    )


if __name__ == "__main__":
    main()
