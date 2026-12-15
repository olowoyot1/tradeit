"""Read-only connectivity smoke test against Hyperliquid testnet public info API."""
import json
from urllib.request import Request, urlopen

BASE_URL = "https://api.hyperliquid-testnet.xyz/info"


def post_info(payload: dict) -> object:
    request = Request(
        BASE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=15) as response:
        if response.status != 200:
            raise RuntimeError(f"Unexpected HTTP status: {response.status}")
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    dex_rows = post_info({"type": "perpDexs"})
    if not isinstance(dex_rows, list):
        raise RuntimeError("perpDexs did not return a list")

    dex_names = []
    for row in dex_rows:
        if isinstance(row, dict) and row.get("name") and row["name"] not in dex_names:
            dex_names.append(row["name"])

    targets = [("", "native"), *((name, name) for name in dex_names)]
    total_markets = 0
    for dex, label in targets:
        payload = {"type": "metaAndAssetCtxs"}
        if dex:
            payload["dex"] = dex
        result = post_info(payload)
        if not isinstance(result, list) or len(result) != 2:
            raise RuntimeError(f"Unexpected metaAndAssetCtxs response for {label}")
        meta, contexts = result
        if not isinstance(meta, dict) or not isinstance(meta.get("universe"), list):
            raise RuntimeError(f"Missing market universe for {label}")
        if not isinstance(contexts, list) or len(meta["universe"]) != len(contexts):
            raise RuntimeError(f"Market/context mismatch for {label}")
        total_markets += len(contexts)

    print(
        "TESTNET_READ_ONLY_SMOKE_OK "
        f"dex_count={len(targets)} market_count={total_markets} "
        "orders_placed=0 withdrawals=0"
    )


if __name__ == "__main__":
    main()
