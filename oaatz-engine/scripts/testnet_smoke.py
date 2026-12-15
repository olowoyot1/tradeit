"""Minimal read-only Hyperliquid testnet connectivity smoke test."""
import json
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE_URL = "https://api.hyperliquid-testnet.xyz/info"


def post_info(payload: dict) -> object:
    request_body = json.dumps(payload).encode("utf-8")
    for attempt in range(4):
        request = Request(
            BASE_URL,
            data=request_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=15) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code != 429 and exc.code not in {500, 502, 503, 504}:
                raise
            if attempt == 3:
                raise
            retry_after = exc.headers.get("Retry-After", "")
            delay = float(retry_after) if retry_after.isdigit() else 2 ** attempt
            time.sleep(min(delay, 10))
    raise RuntimeError("Hyperliquid smoke-test retries exhausted")


def main() -> None:
    dex_rows = post_info({"type": "perpDexs"})
    if not isinstance(dex_rows, list):
        raise TypeError("perpDexs did not return a list")

    dex_names = [
        row["name"]
        for row in dex_rows
        if isinstance(row, dict) and row.get("name")
    ]
    result = post_info({"type": "metaAndAssetCtxs"})
    if not isinstance(result, list) or len(result) != 2:
        raise TypeError("Unexpected native metaAndAssetCtxs response")
    meta, contexts = result
    if not isinstance(meta, dict) or not isinstance(meta.get("universe"), list):
        raise TypeError("Missing native market universe")
    if not isinstance(contexts, list) or len(meta["universe"]) != len(contexts):
        raise ValueError("Native market/context count mismatch")

    hip3_market_count = 0
    first_hip3_dex = dex_names[0] if dex_names else None
    if first_hip3_dex:
        hip3_result = post_info(
            {"type": "metaAndAssetCtxs", "dex": first_hip3_dex}
        )
        if not isinstance(hip3_result, list) or len(hip3_result) != 2:
            raise TypeError("Unexpected HIP-3 metaAndAssetCtxs response")
        hip3_meta, hip3_contexts = hip3_result
        if not isinstance(hip3_meta, dict) or not isinstance(
            hip3_meta.get("universe"), list
        ):
            raise TypeError("Missing HIP-3 market universe")
        if not isinstance(hip3_contexts, list) or len(
            hip3_meta["universe"]
        ) != len(hip3_contexts):
            raise ValueError("HIP-3 market/context count mismatch")
        hip3_market_count = len(hip3_contexts)

    print(
        "TESTNET_READ_ONLY_SMOKE_OK "
        f"hip3_dex_count={len(dex_names)} native_market_count={len(contexts)} "
        f"sample_hip3_dex={first_hip3_dex} sample_hip3_market_count={hip3_market_count} "
        "orders_placed=0 withdrawals=0"
    )


if __name__ == "__main__":
    main()
