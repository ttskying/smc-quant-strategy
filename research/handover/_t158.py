import sys
sys.path.insert(0, r"E:\test\smc_project\hermes\scripts")
sys.path.insert(0, r"E:\test\smc_project\hermes\scripts\v25")
import sim_desk as S
b = S.load_book()
print("rows:", len(b["rows"]))
for r in b["rows"][:6]:
    print(" %-8s %-6s 挂单=%-8s 成交=%-8s 滑=%s%% 来源=%-8s 下单=%s"
          % (r["symbol"], r["name"][:6], r["entry"], r["filled"], r["slip_pct"], r["price_source"], r["submitted_at"]))
h = S.build_simtrade_page()
print()
print("page len:", len(h))
for k in ("下单价格记录", "挂单价", "成交价", "滑", "撮合规则"):
    print("  has %-10s %s" % (k, k in h))
