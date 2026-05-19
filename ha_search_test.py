from __future__ import annotations

import argparse
import asyncio
import json

from air_engine.cloud.home_assistant.client import HomeAssistantClient
from air_engine.cloud.home_assistant.tools import HomeAssistantToolRouter
from air_engine.common.env import load_env_file


async def main() -> None:
    args = parse_args()
    load_env_file()
    router = HomeAssistantToolRouter(HomeAssistantClient.from_env())
    result = await router.handle_tool_call(
        "home_assistant.search_entities",
        {
            "query": args.query,
            "domain": args.domain,
            "limit": args.limit,
        },
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Search Home Assistant entities through AIR.")
    parser.add_argument("query", help="Entity search query, for example 书房灯.")
    parser.add_argument("--domain", default="light")
    parser.add_argument("--limit", type=int, default=10)
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main())
