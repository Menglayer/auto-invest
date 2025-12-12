import os
import base64
import time
import requests
import functions_framework
from urllib.parse import urlencode
from cryptography.hazmat.primitives import serialization

# ================= 配置区域 =================
API_KEY = os.environ.get('BINANCE_API_KEY')
PRIVATE_KEY_B64 = os.environ.get('PRIVATE_KEY_BASE64')
TG_BOT_TOKEN = os.environ.get('TG_BOT_TOKEN')
TG_CHAT_ID = os.environ.get('TG_CHAT_ID')
MY_SECRET_TOKEN = os.environ.get('MY_SECRET_TOKEN')

# --- 🎮 策略配置区域 ---
CURRENT_BASE = 200.0  # 🔥在此修改基础档位

# 深海策略分区配置
# 格式: (阈值 r<x, 倍数, 区域名称, 描述)
# 倍数 > 0: 买入 (Base * 倍数)
# 倍数 < 0: 卖出 (Base * abs(倍数))
STRATEGY_ZONES = [
    (0.60, 2.5, "🌌 **史诗级底部** (ALL IN)", "Price < MA120 (40% Gap)"),
    (0.80, 2.0, "🩸 **深熊重仓区** (Heavy)",  "Price < MA120 (20% Gap)"),
    (0.95, 1.5, "📉 **低估吸筹区** (Buy)",    "Price < MA120 (5% Gap)"),
    (1.05, 1.0, "⚖️ **公允震荡区** (Hold)",   "Buffer Zone (±5%)"),
    (1.35, 0.5, "🛡️ **防守定投区** (Slow)",   "Price > MA120 (Small Gap)"),
    (2.40, 0.0, "🚀 **狂热泡沫区** (Wait)",   "Price > 2.4x (Hold)"),
    (3.50, -1.0, "🔴 **分批止盈区** (Sell)",  "Price > 3.5x (Profit)"),
    (float('inf'), -3.0, "� **逃顶清仓区** (Dump)", "Price > 5.0x (Exit)")
]
# ---------------------------------------

# 固定配置
BASE_URL = 'https://api.binance.com'
SYMBOL = 'BTCUSDT'

# ================= 1. 核心工具函数 =================

def load_private_key():
    """加载 RSA 私钥"""
    try:
        clean_key = PRIVATE_KEY_B64.replace('\\n', '\n').strip()
        key_bytes = base64.b64decode(clean_key)
        return serialization.load_pem_private_key(key_bytes, password=None)
    except Exception as e:
        print(f"私钥加载失败: {e}")
        return None

def send_signed_request(method, endpoint, params=None):
    """发送带 RSA 签名的请求"""
    if params is None: params = {}
    params['timestamp'] = int(time.time() * 1000)
    params['recvWindow'] = 60000 
    query_string = urlencode(params)
    
    private_key = load_private_key()
    if not private_key: return None
    
    try:
        signature = base64.b64encode(
            private_key.sign(query_string.encode('utf-8'))
        ).decode('utf-8')
        params['signature'] = signature
    except Exception as e:
        print(f"签名生成失败: {e}")
        return None
    
    headers = {'X-MBX-APIKEY': API_KEY}
    url = f"{BASE_URL}{endpoint}"
    
    try:
        if method.upper() == 'GET':
            response = requests.get(url, params=params, headers=headers)
        else:
            response = requests.post(url, data=params, headers=headers)
        return response.json() if response.status_code == 200 else None
    except Exception as e:
        print(f"Request Error: {e}")
        return None

def send_telegram_message(message):
    if not TG_BOT_TOKEN or not TG_CHAT_ID: return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TG_CHAT_ID, "text": message, "parse_mode": "Markdown"}
    try: requests.post(url, json=payload, timeout=10)
    except: pass

# ================= 2. 数据与策略 (深海五档版) =================

def get_fng_index():
    try:
        res = requests.get("https://api.alternative.me/fng/?limit=1", timeout=5).json()
        return int(res['data'][0]['value'])
    except: return 50

def get_market_data():
    """获取行情 + 计算 MA120"""
    url = f"{BASE_URL}/api/v3/klines"
    # 取 150 根 K 线计算 MA120
    params = {'symbol': SYMBOL, 'interval': '1d', 'limit': 150}
    try:
        res = requests.get(url, params=params).json()
        closes = [float(k[4]) for k in res]
        
        if len(closes) < 120: return None, None
        
        current_price = closes[-1]
        ma120 = sum(closes[-120:]) / 120
        
        return current_price, ma120
    except:
        return None, None

def calculate_deep_sea_strategy(price, ma120, base_amount):
    """
    🦈 全地形雷达策略 (配置驱动版)
    r = price / ma120
    """
    r = price / ma120
    
    multiplier = 0.0
    zone_name = "Unknown"
    
    # 遍历配置寻找匹配区间
    for threshold, mult, name, desc in STRATEGY_ZONES:
        if r < threshold:
            multiplier = mult
            zone_name = name
            break
            
    final_amount = base_amount * multiplier
    
    # 硬风控：单次不超过基准的 3倍 (仅对买入有效)
    if multiplier > 0:
        final_amount = max(0.0, min(base_amount * 3.0, final_amount))
        # 最小买入额
        if final_amount < 5.0: final_amount = 0.0
    
    return round(final_amount, 1), multiplier, zone_name, r

# ================= 3. 交易执行 =================

def get_spot_balance(asset='USDT'):
    res = send_signed_request('GET', '/api/v3/account')
    if res and 'balances' in res:
        for b in res['balances']:
            if b['asset'] == asset: return float(b['free'])
    return 0.0

def redeem_flexible(asset, amount_needed):
    """从 Simple Earn 活期赎回"""
    pos = send_signed_request('GET', '/sapi/v1/simple-earn/flexible/position', {'asset': asset})
    if not pos or 'rows' not in pos or not pos['rows']: return False, 0
    
    # 找到对应的 asset 持仓
    row = pos['rows'][0] 
    total_earn = float(row['totalAmount'])
    redeem_val = min(total_earn, amount_needed)
    
    # 最小赎回阈值
    if redeem_val < (0.0001 if asset=='BTC' else 1.0): return False, 0
    
    pid = row['productId']
    res = send_signed_request('POST', '/sapi/v1/simple-earn/flexible/redeem', {
        'productId': pid, 'amount': redeem_val, 'destAccount': 'SPOT'
    })
    return (True, redeem_val) if res else (False, 0)

def buy_btc(usdt_amount):
    """市价买入 BTC (按 USDT 金额)"""
    params = {'symbol': SYMBOL, 'side': 'BUY', 'type': 'MARKET', 'quoteOrderQty': usdt_amount}
    return send_signed_request('POST', '/api/v3/order', params)

def sell_btc(btc_amount):
    """市价卖出 BTC (按 BTC 数量)"""
    # 修正精度 (BTC通常保留5-6位小数，避免LOT_SIZE错误)
    qty_str = f"{btc_amount:.6f}"
    params = {'symbol': SYMBOL, 'side': 'SELL', 'type': 'MARKET', 'quantity': qty_str}
    return send_signed_request('POST', '/api/v3/order', params)

# ================= 4. 主入口 =================

@functions_framework.http
def binance_auto_invest(request):
    if request.args.get('token') != MY_SECRET_TOKEN: return 'Unauthorized', 401
    logs = []
    
    try:
        # 1. 获取数据
        price, ma120 = get_market_data()
        fng = get_fng_index()
        
        if not price or not ma120:
            send_telegram_message("❌ 行情获取失败")
            return "Error", 500
            
        # 2. 计算策略
        target_val, mult, zone, r_ratio = calculate_deep_sea_strategy(price, ma120, CURRENT_BASE)
        
        # 3. 基础日志
        deviation = (r_ratio - 1) * 100
        logs.append(f"🦈 **MA120 深海雷达**")
        logs.append(f"⚙️ 基准: `{int(CURRENT_BASE)} U`")
        logs.append(f"💎 现价: `${price:,.0f}`")
        logs.append(f"📏 年线: `${ma120:,.0f}`")
        logs.append(f"📊 偏离: `{deviation:+.2f}%` (r={r_ratio:.3f})")
        logs.append(f"😨 情绪: `{fng}`")
        logs.append(f"------------------")
        
        # 4. 判断方向
        if mult == 0:
            logs.append(f"{zone}")
            logs.append("⏸️ **策略建议: 观望 (Hold)**")
            send_telegram_message("\n".join(logs))
            return "Hold", 200

        elif mult > 0:
            # === 买入逻辑 (Buy BTC) ===
            buy_usdt = abs(target_val)
            logs.append(f"{zone}")
            logs.append(f"🟢 **策略: 买入 (Buy)**")
            logs.append(f"系数: `{mult}x`")
            logs.append(f"计划: `{buy_usdt} U`")
            
            # --- 资金检查 & 赎回 (Polling) ---
            spot_bal = get_spot_balance('USDT')
            if spot_bal < buy_usdt:
                shortfall = buy_usdt - spot_bal + 1
                success, val = redeem_flexible('USDT', shortfall)
                if success:
                    logs.append(f"🔄 赎回 USDT: `{val:.1f}`")
                    # 轮询检查到账 (最多10秒)
                    for _ in range(10):
                        time.sleep(1)
                        spot_bal = get_spot_balance('USDT')
                        if spot_bal >= buy_usdt: break
            
            # 修正最终金额
            final_buy = min(buy_usdt, spot_bal)
            if final_buy < 11:
                logs.append("⚠️ USDT 余额不足 11U，跳过")
                send_telegram_message("\n".join(logs))
                return "No Funds", 200
                
            # 下单
            res = buy_btc(final_buy)
            if res and 'cummulativeQuoteQty' in res:
                logs.append(f"✅ **成交**: `${float(res['cummulativeQuoteQty']):.1f}`")
                logs.append(f"获得: `{float(res['executedQty']):.6f} BTC`")
            else:
                logs.append(f"❌ 下单失败")

        else:
            # === 卖出逻辑 (Sell BTC) ===
            sell_usdt_target = abs(target_val) # 这里 target_val 是 Base * mult (负数)
            sell_btc_est = sell_usdt_target / price
            
            logs.append(f"{zone}")
            logs.append(f"🔴 **策略: 止盈 (Sell)**")
            logs.append(f"系数: `{mult}x`")
            logs.append(f"目标: `${sell_usdt_target:.0f}` (~{sell_btc_est:.4f} BTC)")
            
            # --- 资金检查 & 赎回 BTC ---
            spot_btc = get_spot_balance('BTC')
            if spot_btc < sell_btc_est:
                shortfall = sell_btc_est - spot_btc + 0.0001
                success, val = redeem_flexible('BTC', shortfall)
                if success:
                    logs.append(f"🔄 赎回 BTC: `{val:.4f}`")
                    # 轮询
                    for _ in range(10):
                        time.sleep(1)
                        spot_btc = get_spot_balance('BTC')
                        if spot_btc >= sell_btc_est: break
            
            # 修正最终数量
            final_sell_btc = min(sell_btc_est, spot_btc)
            # 最小交易额检查 (假设 10U)
            if (final_sell_btc * price) < 10:
                 logs.append("⚠️ BTC 余额不足 (Value < 10U)，跳过")
                 send_telegram_message("\n".join(logs))
                 return "No Asset", 200

            # 下单
            res = sell_btc(final_sell_btc)
            if res and 'cummulativeQuoteQty' in res:
                logs.append(f"✅ **止盈**: `{float(res['executedQty']):.6f} BTC`")
                logs.append(f"回笼: `${float(res['cummulativeQuoteQty']):.1f}`")
            else:
                logs.append(f"❌ 下单失败")

        send_telegram_message("\n".join(logs))
        return "OK", 200

    except Exception as e:
        send_telegram_message(f"⚠️ 脚本崩溃: {str(e)}")
        return "Error", 500
