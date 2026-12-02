from risk import *
# 10 WETH @ $3000 collateral (LT 0.83, bonus 5%), 20,000 USDC debt
pos=[Reserve("WETH",3000,10,0,0.83,0.05), Reserve("USDC",1.0,0,20000,0.78,0.045)]
hf=health_factor(pos); print("HF", round(hf,4))                     # 24900/20000 = 1.245
lp=liquidation_price(pos,"WETH"); print("WETH liq price", round(lp,2))  # 20000/(10*0.83)=2409.64
assert abs(health_factor(apply_shock(pos,{"WETH":lp/3000}))-1)<1e-9
print("HF after -30%:", round(health_factor(apply_shock(pos,{"WETH":0.7})),4))
out=simulate_liquidation(apply_shock(pos,{"WETH":0.7})); print(out)
# lecture-style check: $40 repaid -> $42 seized with 5% bonus
small=[Reserve("WETH",1,50,0,0.8,0.05),Reserve("USDC",1,0,80,0.8,0.05)]
o=simulate_liquidation(small); print("repaid",o.debt_repaid_usd,"seized",o.collateral_seized_usd)
# same asset on both sides: no liquidation price
print("loop:", liquidation_price([Reserve("WETH",3000,10,8,0.83,0.05)],"WETH"))
