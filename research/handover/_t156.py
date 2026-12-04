import sys
sys.path.insert(0, r"E:\test\smc_project\hermes\scripts")
sys.path.insert(0, r"E:\test\smc_project\hermes\scripts\v25")
import sim_desk as S
st = S.load_live_status()
print("session:", st["session"], "| last_tick:", st["last_tick"], "| fresh:", st["fresh_sec"], "s")
print("positions:", len(st["positions"]), "| events:", len(st["events"]), "| tick_symbols:", st["tick_symbols"])
for p in st["positions"][:8]:
    print("  %-7s %-6s %-14s mark=%-7s hi=%-7s lo=%-7s toTP1=%-7s toSL=%-7s tp1=%s pnl=%s"
          % (p["code"], p["name"][:6], p["status_text"], p["mark"], p["hi"], p["lo"], p["to_tp1"], p["to_sl"], p["tp1_hit"], p["pnl_pct"]))
print()
print("events:", st["events"][:2])
h = S.build_live_section(st)
print("html len:", len(h), "| livebox:", "livebox" in h)
