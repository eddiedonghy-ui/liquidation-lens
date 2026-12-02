"""Validate risk.health_factor against Aave's getUserAccountData.

Finds recent borrowers from Borrow events, then compares HFs.
Usage:  python check_hf.py            (needs ETH_RPC_URL in .env or environment)
        python check_hf.py 0xABC...   (check one address in detail)
"""
import sys
from dotenv import load_dotenv
from web3 import Web3
from aave_reader import AaveReader
from risk import health_factor, liquidation_price

load_dotenv()
r = AaveReader()

BORROW_TOPIC = Web3.keccak(text="Borrow(address,address,address,uint256,uint8,uint256,uint16)").hex()
if not BORROW_TOPIC.startswith("0x"):
    BORROW_TOPIC = "0x" + BORROW_TOPIC


def recent_borrowers(n=20, max_requests=300):
    """Scan backwards for Borrow events. Free RPC tiers cap the block range
    per request, so start wide and shrink to 10 blocks if the node refuses."""
    users, end, window = [], r.w3.eth.block_number, 400
    for i in range(max_requests):
        try:
            logs = r.w3.eth.get_logs({"address": r.pool.address, "topics": [BORROW_TOPIC],
                                      "fromBlock": end - window + 1, "toBlock": end})
        except Exception:
            if window > 10:
                window = 10
                print("RPC limits log range -> scanning 10 blocks per request")
                continue
            raise
        for lg in logs:
            u = Web3.to_checksum_address("0x" + lg["topics"][2].hex()[-40:])
            if u not in users:
                users.append(u)
        end -= window
        if i % 10 == 0:
            print(f"  scanned back to block {end}, found {len(users)} borrowers", flush=True)
        if len(users) >= n:
            break
    return users[:n]


def detail(addr):
    s = r.account_summary(addr)
    pos = r.position(addr)
    print(f"\n{addr}  (e-mode {s['emode']})")
    for x in pos:
        lp = liquidation_price(pos, x.symbol) if x.collateral > 0 else None
        print(f"  {x.symbol:8s} price ${x.price:,.2f}  coll {x.collateral:,.4f}  debt {x.debt:,.4f}  "
              f"LT {x.liq_threshold:.2%}  bonus {x.liq_bonus:.2%}"
              + (f"  -> liquidation at ${lp:,.2f}" if lp else ""))
    print(f"  HF Aave {s['health_factor']:.6f} | ours {health_factor(pos):.6f}")


if len(sys.argv) > 1:
    detail(sys.argv[1])
    sys.exit()

print("Finding recent Aave v3 borrowers...", flush=True)
ok = total = 0
for addr in recent_borrowers():
    s = r.account_summary(addr)
    if s["debt_usd"] < 1:
        continue
    ours = health_factor(r.position(addr))
    err = abs(ours / s["health_factor"] - 1)
    total += 1
    ok += err < 0.001
    flag = "OK   " if err < 0.001 else ("EMODE" if s["emode"] else "DIFF ")
    print(f"{flag} {addr}  Aave {s['health_factor']:.5f}  ours {ours:.5f}  err {err:.4%}  debt ${s['debt_usd']:,.0f}")
print(f"\n{ok}/{total} within 0.1%")
