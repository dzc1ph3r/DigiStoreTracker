"""Use offline structured tools before conversational provider/UI integration."""

import argparse
import json
import sys

from .agent import Copilot
from .permissions import Policy
from .schemas import CopilotError, ToolCall, json_object


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, help='Existing local DigiBytes ledger; opened read-only.')
    parser.add_argument('--tool', default='get_business_summary')
    parser.add_argument('--arguments', default='{"currency":"USD"}', help='Strict JSON tool arguments, with money in integer minor units.')
    parser.add_argument('--list-tools', action='store_true')
    parser.add_argument('--allow-drafts', action='store_true', help='Allow session-only price previews; never executes changes.')
    parser.add_argument('--allow-balances', action='store_true', help='Permit reading manually tracked account balances.')
    args = parser.parse_args()
    agent = Copilot(args.database, policy=Policy(allow_drafts=args.allow_drafts, allow_balances=args.allow_balances))
    try:
        if args.list_tools:
            value = [json.loads(schema) for schema in agent.tool_schemas()]
        else:
            value = agent.call(ToolCall('cli-1', args.tool, json_object(args.arguments))).to_dict()
        print(json.dumps(value, ensure_ascii=False, indent=2))
    except CopilotError as exc:
        print(json.dumps(dict(ok=False, code=exc.code, error=str(exc))), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
