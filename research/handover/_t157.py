import sys
sys.path.insert(0, r"E:\test\smc_project\hermes\scripts")
sys.path.insert(0, r"E:\test\smc_project\hermes\scripts\v25")
import sim_desk as S
st = S.load_live_status()
print("session:", st["session"], "| fresh:", st["fresh_sec"], "s | events:", len(st["events"]))
for e in st["events"][:6]:
    print("  ", e.get("ts"), e.get("kind"), e.get("code"), e.get("name"), e.get("price"), e.get("exit_reason"), e.get("pnl_pct"))
h = S.build_live_section(st)
print("html len:", len(h))
print("has 实时状态:", "实时状态" in h, "| has 触发事件流:", "触发事件流" in h, "| has 跌%触及:", "触及" in h)
