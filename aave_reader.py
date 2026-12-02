"""Liquidation Lens - read an Aave v3 (Ethereum mainnet) position over RPC.

Only the PoolAddressesProvider address is hard-coded; every other contract
(Pool, AaveOracle, ProtocolDataProvider) is looked up from it.
"""
import os
from web3 import Web3
from risk import Reserve

ADDRESSES_PROVIDER = "0x2f39d218133AFaB8F2B819B1066c7E434Ad94E9e"  # Aave v3 Ethereum

ABI_PROVIDER = [
    {"name": "getPool", "inputs": [], "outputs": [{"type": "address"}], "stateMutability": "view", "type": "function"},
    {"name": "getPriceOracle", "inputs": [], "outputs": [{"type": "address"}], "stateMutability": "view", "type": "function"},
    {"name": "getPoolDataProvider", "inputs": [], "outputs": [{"type": "address"}], "stateMutability": "view", "type": "function"},
]
ABI_POOL = [
    {"name": "getUserAccountData", "inputs": [{"name": "user", "type": "address"}],
     "outputs": [{"name": "totalCollateralBase", "type": "uint256"}, {"name": "totalDebtBase", "type": "uint256"},
                 {"name": "availableBorrowsBase", "type": "uint256"}, {"name": "currentLiquidationThreshold", "type": "uint256"},
                 {"name": "ltv", "type": "uint256"}, {"name": "healthFactor", "type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"name": "getReservesList", "inputs": [], "outputs": [{"type": "address[]"}], "stateMutability": "view", "type": "function"},
    {"name": "getUserConfiguration", "inputs": [{"name": "user", "type": "address"}],
     "outputs": [{"components": [{"name": "data", "type": "uint256"}], "type": "tuple"}],
     "stateMutability": "view", "type": "function"},
    {"name": "getUserEMode", "inputs": [{"name": "user", "type": "address"}], "outputs": [{"type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    # Aave v3.2+ e-mode: per-category collateral config + bitmap of eligible reserves
    {"name": "getEModeCategoryCollateralConfig", "inputs": [{"name": "id", "type": "uint8"}],
     "outputs": [{"components": [{"name": "ltv", "type": "uint16"}, {"name": "liquidationThreshold", "type": "uint16"},
                                 {"name": "liquidationBonus", "type": "uint16"}], "type": "tuple"}],
     "stateMutability": "view", "type": "function"},
    {"name": "getEModeCategoryCollateralBitmap", "inputs": [{"name": "id", "type": "uint8"}],
     "outputs": [{"type": "uint128"}], "stateMutability": "view", "type": "function"},
    {"name": "getEModeCategoryLabel", "inputs": [{"name": "id", "type": "uint8"}],
     "outputs": [{"type": "string"}], "stateMutability": "view", "type": "function"},
]
ABI_DATA = [
    {"name": "getAllReservesTokens", "inputs": [],
     "outputs": [{"components": [{"name": "symbol", "type": "string"}, {"name": "tokenAddress", "type": "address"}], "type": "tuple[]"}],
     "stateMutability": "view", "type": "function"},
    {"name": "getUserReserveData", "inputs": [{"name": "asset", "type": "address"}, {"name": "user", "type": "address"}],
     "outputs": [{"name": "currentATokenBalance", "type": "uint256"}, {"name": "currentStableDebt", "type": "uint256"},
                 {"name": "currentVariableDebt", "type": "uint256"}, {"name": "principalStableDebt", "type": "uint256"},
                 {"name": "scaledVariableDebt", "type": "uint256"}, {"name": "stableBorrowRate", "type": "uint256"},
                 {"name": "liquidityRate", "type": "uint256"}, {"name": "stableRateLastUpdated", "type": "uint40"},
                 {"name": "usageAsCollateralEnabled", "type": "bool"}],
     "stateMutability": "view", "type": "function"},
    {"name": "getReserveConfigurationData", "inputs": [{"name": "asset", "type": "address"}],
     "outputs": [{"name": "decimals", "type": "uint256"}, {"name": "ltv", "type": "uint256"},
                 {"name": "liquidationThreshold", "type": "uint256"}, {"name": "liquidationBonus", "type": "uint256"},
                 {"name": "reserveFactor", "type": "uint256"}, {"name": "usageAsCollateralEnabled", "type": "bool"},
                 {"name": "borrowingEnabled", "type": "bool"}, {"name": "stableBorrowRateEnabled", "type": "bool"},
                 {"name": "isActive", "type": "bool"}, {"name": "isFrozen", "type": "bool"}],
     "stateMutability": "view", "type": "function"},
    {"name": "getLiquidationProtocolFee", "inputs": [{"name": "asset", "type": "address"}], "outputs": [{"type": "uint256"}],
     "stateMutability": "view", "type": "function"},
]
ABI_ORACLE = [
    {"name": "getAssetPrice", "inputs": [{"name": "asset", "type": "address"}], "outputs": [{"type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"name": "getSourceOfAsset", "inputs": [{"name": "asset", "type": "address"}], "outputs": [{"type": "address"}],
     "stateMutability": "view", "type": "function"},
]

# Chainlink-style feed / Aave price adapter (all optional: wrapped in try/except)
ABI_FEED = [
    {"name": "description", "inputs": [], "outputs": [{"type": "string"}], "stateMutability": "view", "type": "function"},
    {"name": "latestRoundData", "inputs": [],
     "outputs": [{"name": "roundId", "type": "uint80"}, {"name": "answer", "type": "int256"},
                 {"name": "startedAt", "type": "uint256"}, {"name": "updatedAt", "type": "uint256"},
                 {"name": "answeredInRound", "type": "uint80"}],
     "stateMutability": "view", "type": "function"},
    # Aave price-cap adapters wrap a Chainlink feed; these getters expose it
    {"name": "ASSET_TO_USD_AGGREGATOR", "inputs": [], "outputs": [{"type": "address"}],
     "stateMutability": "view", "type": "function"},
    {"name": "BASE_TO_USD_AGGREGATOR", "inputs": [], "outputs": [{"type": "address"}],
     "stateMutability": "view", "type": "function"},
]


class AaveReader:
    def __init__(self, rpc_url=None):
        self.w3 = Web3(Web3.HTTPProvider(rpc_url or os.environ["ETH_RPC_URL"]))
        prov = self.w3.eth.contract(address=ADDRESSES_PROVIDER, abi=ABI_PROVIDER)
        self.pool = self.w3.eth.contract(address=prov.functions.getPool().call(), abi=ABI_POOL)
        self.oracle = self.w3.eth.contract(address=prov.functions.getPriceOracle().call(), abi=ABI_ORACLE)
        self.data = self.w3.eth.contract(address=prov.functions.getPoolDataProvider().call(), abi=ABI_DATA)
        self.reserves = self.pool.functions.getReservesList().call()
        self.symbols = {t[1]: t[0] for t in self.data.functions.getAllReservesTokens().call()}

    def account_summary(self, user):
        """Aave's own numbers, used to validate our recomputation."""
        user = Web3.to_checksum_address(user)
        c, d, avail, lt, ltv, hf = self.pool.functions.getUserAccountData(user).call()
        cat = self.pool.functions.getUserEMode(user).call()
        em = self.emode_config(cat)
        return {"emode_label": em["label"] if em else "","collateral_usd": c / 1e8, "debt_usd": d / 1e8, "avg_liq_threshold": lt / 1e4,
                "health_factor": hf / 1e18 if d > 0 else float("inf"),
                "emode": cat}

    def position(self, user):
        """Per-asset position as a list of risk.Reserve."""
        user = Web3.to_checksum_address(user)
        bits = self.pool.functions.getUserConfiguration(user).call()[0]
        emode = self.emode_config(self.pool.functions.getUserEMode(user).call())
        rows = []
        for i, asset in enumerate(self.reserves):
            if (bits >> (2 * i)) & 3 == 0:          # bit 2i = borrowing, bit 2i+1 = collateral
                continue
            u = self.data.functions.getUserReserveData(asset, user).call()
            cfg = self.data.functions.getReserveConfigurationData(asset).call()
            dec = 10 ** cfg[0]
            try:
                fee = self.data.functions.getLiquidationProtocolFee(asset).call() / 1e4
            except Exception:
                fee = 0.1
            lt, bonus = cfg[2] / 1e4, max(cfg[3] / 1e4 - 1, 0.0)
            if emode and (emode["bitmap"] >> i) & 1:      # asset is e-mode collateral
                lt, bonus = emode["lt"], emode["bonus"]
            rows.append(Reserve(
                symbol=self.symbols.get(asset, asset[:8]),
                price=self.oracle.functions.getAssetPrice(asset).call() / 1e8,
                collateral=u[0] / dec if u[8] else 0.0,
                debt=(u[1] + u[2]) / dec,
                liq_threshold=lt,
                liq_bonus=bonus,
                protocol_fee=fee,
            ))
        return rows

    def emode_config(self, cat):
        """E-mode category -> {'label','lt','bonus','bitmap'} (None if not in e-mode).
        Collateral listed in the category's bitmap uses the category's LT and bonus."""
        if cat == 0:
            return None
        c = self.pool.functions.getEModeCategoryCollateralConfig(cat).call()
        try:
            label = self.pool.functions.getEModeCategoryLabel(cat).call()
        except Exception:
            label = f"category {cat}"
        return {"label": label, "lt": c[1] / 1e4, "bonus": max(c[2] / 1e4 - 1, 0.0),
                "bitmap": self.pool.functions.getEModeCategoryCollateralBitmap(cat).call()}

    def oracle_source(self, symbol):
        """Chainlink feed (or adapter) Aave uses for an asset."""
        asset = next(a for a, s in self.symbols.items() if s == symbol)
        return self.oracle.functions.getSourceOfAsset(asset).call()

    def oracle_info(self, symbol):
        """What Aave's oracle reads for this asset: source contract, its description,
        and when its price last changed. Aave often wraps Chainlink feeds in adapters
        (e.g. price caps, exchange-rate feeds), so every field is best-effort."""
        src = self.oracle_source(symbol)
        feed = self.w3.eth.contract(address=src, abi=ABI_FEED)
        info = {"asset": symbol, "source": src, "description": "", "updated_at": None}
        try:
            info["description"] = feed.functions.description().call()
        except Exception:
            pass
        info["underlying"] = None
        try:
            _, _, _, updated, _ = feed.functions.latestRoundData().call()
            info["updated_at"] = updated or None   # some adapters return 0
        except Exception:
            pass
        if info["updated_at"] is None:
            # Price-cap adapter: follow it to the Chainlink feed it wraps
            for getter in ("ASSET_TO_USD_AGGREGATOR", "BASE_TO_USD_AGGREGATOR"):
                try:
                    under = getattr(feed.functions, getter)().call()
                    uf = self.w3.eth.contract(address=under, abi=ABI_FEED)
                    _, _, _, updated, _ = uf.functions.latestRoundData().call()
                    info["updated_at"] = updated or None
                    info["underlying"] = under
                    try:
                        info["underlying_description"] = uf.functions.description().call()
                    except Exception:
                        pass
                    break
                except Exception:
                    continue
        return info
