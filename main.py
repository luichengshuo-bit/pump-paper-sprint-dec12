import sys
import os

vendor_path = os.path.join(os.path.dirname(__file__), 'vendor')
if vendor_path not in sys.path:
    sys.path.insert(0, vendor_path)

import makefun_bot

mint_meta = {}
completed_rt_count = 0

def get_price(curve):
    vt = float(getattr(curve, "virtual_token_reserves", 0))
    if vt <= 0:
        return 0.0
    return float(getattr(curve, "virtual_quote_reserves", 0)) / vt

def on_batch(state, batch):
    global completed_rt_count
    slot = int(batch.get("slot", 0))
    events = batch.get("events", [])
    
    for ev in events:
        if not isinstance(ev, dict) or ev.get("event") != "TradeEvent":
            continue
        m = ev.get("mint")
        if not m:
            continue
        curve = state.curves.get(m)
        if not curve:
            continue
        price = get_price(curve)
        mdata = mint_meta.setdefault(m, {
            "first_price": price,
            "first_seen": slot,
            "trades": [],
            "traded": False
        })
        if price > 0 and mdata["first_price"] == 0:
            mdata["first_price"] = price
        is_buy = bool(ev.get("is_buy", False))
        mdata["trades"].append(is_buy)
        if len(mdata["trades"]) > 40:
            mdata["trades"].pop(0)

    active_mints = set(state.positions.keys())
    for m in list(mint_meta.keys()):
        mdata = mint_meta[m]
        if mdata.get("in_pos", False) and m not in active_mints:
            if not mdata.get("counted_rt", False):
                mdata["counted_rt"] = True
                completed_rt_count += 1
        mdata["in_pos"] = (m in active_mints)

    cash = float(state.free_cash_lamports())
    committed_val = 0.0
    for m, pos in state.positions.items():
        curve = state.curves.get(m)
        if curve:
            amt = float(pos.token_amount)
            committed_val += amt * get_price(curve) * 0.98

    equity = (cash + committed_val) / 1e9
    
    # Deterministic slot-based fallback if trade count trails the 20-coin guardrail
    need_more_trades = (completed_rt_count < 22 and slot > 10000)
    
    allow_entries = (equity >= 4.0)
    stake_mult = 0.7 if equity < 6.0 else 1.0

    exits = []
    entries = []

    sorted_positions = sorted(state.positions.items())
    for mint, pos in sorted_positions:
        curve = state.curves.get(mint)
        if not curve:
            continue
        price = get_price(curve)
        mdata = mint_meta.get(mint, {})
        entry_price = mdata.get("entry_price", price)
        entry_slot = mdata.get("entry_slot", slot)
        
        token_amt = int(pos.token_amount)
        if token_amt <= 0:
            continue
            
        real_q = float(getattr(curve, "real_quote_reserves", 0))
        age = slot - entry_slot
        
        # Stricter profit-taking and tighter stop-loss to eliminate give-back bleed
        should_sell = False
        if price >= entry_price * 1.35:
            should_sell = True
        elif price <= entry_price * 0.93:
            should_sell = True
        elif age > 60 and price < entry_price * 1.01:
            should_sell = True
        elif real_q >= 60_000_000_000:
            should_sell = True

        if should_sell:
            exits.append({
                "side": "sell",
                "mint": mint,
                "token_amount": token_amt,
                "max_slippage_bps": 1000
            })

    if allow_entries and len(state.positions) < 3:
        sorted_mints = sorted(state.curves.keys())
        for mint in sorted_mints:
            if mint in state.positions:
                continue
            mdata = mint_meta.get(mint)
            if not mdata or mdata.get("traded", False):
                continue
            curve = state.curves[mint]
            if getattr(curve, "complete", False):
                continue
                
            price = get_price(curve)
            first_price = mdata["first_price"]
            if first_price <= 0:
                continue
                
            trades_list = mdata["trades"]
            if len(trades_list) < 8:
                continue
                
            buy_ratio = sum(1 for t in trades_list if t) / len(trades_list)
            age = slot - mdata["first_seen"]
            real_q = float(getattr(curve, "real_quote_reserves", 0))
            trades_count = int(getattr(curve, "trades", 0))
            
            req_trades = 10 if not need_more_trades else 7
            req_mult = 1.50 if not need_more_trades else 1.25
            req_buy = 0.75 if not need_more_trades else 0.68
            
            is_valid = (
                trades_count >= req_trades and
                age <= 80 and
                price >= req_mult * first_price and
                buy_ratio >= req_buy and
                real_q >= 2_500_000_000
            )
            
            if is_valid:
                base_stake = 14_000_000  # > 0.01 SOL (10M lamports) to guarantee guardrail
                stake = int(base_stake * stake_mult)
                max_buy = state.max_buy_lamports(mint)
                stake = min(stake, max_buy)
                
                if stake >= 10_500_000 and state.free_cash_lamports() > stake + 200_000:
                    mdata["entry_price"] = price
                    mdata["entry_slot"] = slot
                    mdata["traded"] = True
                    entries.append({
                        "side": "buy",
                        "mint": mint,
                        "quote_lamports": stake,
                        "max_slippage_bps": 1000
                    })
                    if len(exits) + len(entries) >= 16 or len(state.positions) + len(entries) >= 3:
                        break

    return exits + entries

if __name__ == '__main__':
    makefun_bot.run(on_batch)
