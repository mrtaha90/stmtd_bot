import time
import requests
import threading
import queue
import pandas as pd
import numpy as np
from datetime import datetime
from binance.um_futures import UMFutures as Client

# API Bilgileri (env dosyasından çekmen önerilir)
BINANCE_API_KEY = "UrQoZikSjs7Ng6zlNF3nWItFPgc4SOhEfRdBfCIOWg3ghldKgQrrGja7FcWisnOv"
BINANCE_SECRET_KEY = "HXl11EcTTh11hzURM17R4BV6xCkAYJPlJaDknF1l44cjt1AKJrOoFz1IW3okpDBl"
TELEGRAM_TOKEN = "8059582846:AAHWiHwPW-kY1CWyyesdEyO7DgnYiSeAWKA"
TELEGRAM_CHAT_ID = "5283753258"

# Binance API istemcisi (FUTURES)
client = Client(key=BINANCE_API_KEY, secret=BINANCE_SECRET_KEY)

# --- Telegram Mesaj Gönderme Fonksiyonu ---
def send_telegram(message):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    data = {"chat_id": TELEGRAM_CHAT_ID, "text": message}
    try:
        response = requests.post(url, data=data)
        response.raise_for_status() 
        print(f"Telegram mesajı başarıyla gönderildi: {message}")
    except requests.exceptions.RequestException as e:
        print(f"Telegram mesajı gönderilemedi - İstek Hatası: {e}")
        if hasattr(e, 'response') and e.response is not None:
            print(f"Telegram API hata kodu: {e.response.status_code}")
            print(f"Telegram API hata yanıtı: {e.response.text}")
    except Exception as e:
        print(f"Bilinmeyen bir hata oluştu: {e}")

# --- Sembolleri Alma Fonksiyonu (FUTURES Piyasası için güncellendi) ---
def get_symbols(retries=3, delay=5):
    for attempt in range(retries):
        try:
            info = client.exchange_info()
            return [s["symbol"] for s in info["symbols"] if s["quoteAsset"] == "USDT" and s["contractType"] == "PERPETUAL"]
        except requests.exceptions.Timeout as e:
            print(f"Binance API zaman aşımı hatası (Deneme {attempt + 1}/{retries}): {e}")
            if attempt < retries - 1:
                time.sleep(delay) 
            else:
                send_telegram(f"Hata: Binance'dan futures semboller alınamadı ({retries} denemeden sonra). Bot durduruluyor. Detay: {e}")
                return []
        except Exception as e:
            print(f"Semboller alınamadı (Deneme {attempt + 1}/{retries}): {e}")
            if attempt < retries - 1:
                time.sleep(delay) 
            else:
                send_telegram(f"Hata: Binance'dan futures semboller alınamadı ({retries} denemeden sonra). Bot durduruluyor. Detay: {e}")
                return []
    return []

# --- Heikin Ashi Hesaplama ---
def heikin_ashi(df):
    df = df.copy()
    ha_open_list = [(df['open'].iloc[0] + df['close'].iloc[0]) / 2]
    
    for i in range(1, len(df)):
        prev_ha_close = df['ha_close'].iloc[i-1] if 'ha_close' in df.columns and i > 0 else df['close'].iloc[i-1]
        ha_open_list.append((ha_open_list[i-1] + prev_ha_close) / 2)
                                                                                                        
    df['ha_open'] = ha_open_list
    df['ha_close'] = (df['open'] + df['high'] + df['low'] + df['close']) / 4
    df['ha_high'] = df[['high', 'ha_open', 'ha_close']].max(axis=1)
    df['ha_low'] = df[['low', 'ha_open', 'ha_close']].min(axis=1)
    return df

# --- Supertrend Hesaplama ---
def supertrend(df, period, multiplier):
    
    hl2 = (df['ha_high'] + df['ha_low']) / 2

    tr1 = df['ha_high'] - df['ha_low']
    tr2 = abs(df['ha_high'] - df['ha_close'].shift(1))
    tr3 = abs(df['ha_low'] - df['ha_close'].shift(1))
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(span=period, adjust=False).mean()

    upperband = hl2 + (multiplier * atr)
    lowerband = hl2 - (multiplier * atr)

    final_upperband = [0.0] * len(df)
    final_lowerband = [0.0] * len(df)

    for i in range(len(df)):
        if i == 0:
            final_upperband[i] = upperband[i]
            final_lowerband[i] = lowerband[i]
        else:
            if df['ha_close'][i-1] < final_upperband[i-1]:
                final_upperband[i] = min(upperband[i], final_upperband[i-1])
            else:
                final_upperband[i] = upperband[i]
            
            if df['ha_close'][i-1] > final_lowerband[i-1]:
                final_lowerband[i] = max(lowerband[i], final_lowerband[i-1])
            else:
                final_lowerband[i] = lowerband[i]

    trend = [True] * len(df) 
    for i in range(1, len(df)):
        if df['ha_close'][i] > final_upperband[i]: 
            trend[i] = True 
        elif df['ha_close'][i] < final_lowerband[i]: 
            trend[i] = False
        else:
            trend[i] = trend[i-1] 

    df['supertrend_direction'] = trend 

    df['supertrend_long_signal'] = (df['supertrend_direction'] == True) & (df['supertrend_direction'].shift(1) == False)
    df['supertrend_short_signal'] = (df['supertrend_direction'] == False) & (df['supertrend_direction'].shift(1) == True)

    return df

# --- Wavetrend Hesaplama ---
def compute_wavetrend(df, channel_length=15, average_length=12):
    ap = (df['ha_high'] + df['ha_low'] + df['ha_close']) / 3
    esa = ap.ewm(span=channel_length, adjust=False).mean() 
    d = abs(ap - esa).ewm(span=channel_length, adjust=False).mean() 
    
    ci = (ap - esa) / (0.015 * d + 1e-9) 
    
    tci = ci.ewm(span=average_length, adjust=False).mean() 
    df['wt1'] = tci
    df['wt2'] = tci.rolling(4).mean() 
    return df

# --- Wavetrend Kesişim Kontrolü ---
def wavetrend_cross(df):
    wt1 = df['wt1']
    wt2 = df['wt2']
    
    is_wt_long = False
    is_wt_short = False

    if len(df) < 2 or wt1.isnull().all() or wt2.isnull().all():
        return False, False

    for i in range(1, min(len(df), 11)): 
        prev_i = i + 1 
        if prev_i > len(df): 
            continue

        if (wt1.iloc[-i] > wt2.iloc[-i] and 
            wt1.iloc[-prev_i] <= wt2.iloc[-prev_i] and 
            wt1.iloc[-i] <= -55): 
            is_wt_long = True
            break 
        
        if (wt1.iloc[-i] < wt2.iloc[-i] and 
            wt1.iloc[-prev_i] >= wt2.iloc[-prev_i] and 
            wt1.iloc[-i] >= 55): 
            is_wt_short = True
            break 
            
    return is_wt_long, is_wt_short

# --- Sembol Analizi ---
def analyze_symbol(symbol):
    try:
        klines = client.klines(symbol, "15m", limit=200) 
        if not klines: 
            print(f"{symbol} için mum verisi alınamadı, atlanıyor.")
            return

        df = pd.DataFrame(klines, columns=["time","open","high","low","close","volume","close_time",
                                            "qav","trades","tbb","tbq","ignore"])
        df[['open','high','low','close']] = df[['open','high','low','close']].astype(float)
        
        df = heikin_ashi(df)

        df.dropna(inplace=True) 
        if len(df) < max(13, 10, 15) + 5: 
              print(f"{symbol} için yeterli veri bulunamadı, atlanıyor.")
              return
        
        df_main_st = supertrend(df.copy(), period=13, multiplier=5)
        main_trend_up = df_main_st['supertrend_direction'].iloc[-1] 

        df_signal_st = supertrend(df.copy(), period=10, multiplier=2.7) 
        is_signal_long = df_signal_st['supertrend_long_signal'].iloc[-1] 
        is_signal_short = df_signal_st['supertrend_short_signal'].iloc[-1] 

        df = compute_wavetrend(df) 
        is_wt_long, is_wt_short = wavetrend_cross(df) 
        
        # --- Sinyal Birleştirme Mantığı ---
        if (main_trend_up == True) and \
           (is_signal_long == True) and \
           (is_wt_long == True):
            send_telegram(f"🟢 LONG sinyali (FUTURES): {symbol}")
        
        elif (main_trend_up == False) and \
             (is_signal_short == True) and \
             (is_wt_short == True):
            send_telegram(f"🔴 SHORT sinyali (FUTURES): {symbol}")
        
    except requests.exceptions.Timeout as e:
        print(f"{symbol} klines verisi alınırken zaman aşımı hatası: {e}")
    except Exception as e:
        print(f"{symbol} analizi sırasında genel hata: {e}")

# --- İş Parçacığı Fonksiyonları ---
def worker(symbol_queue):
    while not symbol_queue.empty():
        symbol = symbol_queue.get()
        print(f"Kontrol ediliyor: {symbol}")
        analyze_symbol(symbol)
        symbol_queue.task_done()

def run_scan(thread_count=5):
    symbols = get_symbols()
    if not symbols: 
        print("Sembol listesi boş, tarama başlatılamıyor.")
        return
        
    q = queue.Queue()
    for s in symbols:
        q.put(s)
    threads = []
    for _ in range(thread_count):
        t = threading.Thread(target=worker, args=(q,))
        t.start()
        threads.append(t)
    q.join() 
    for t in threads:
        t.join() 

# --- Ana Çalışma Bloğu (Güncellenmiş Kısım) ---
if __name__ == "__main__":
    print("🚀 Bot Başlatılıyor (FUTURES Piyasası)...")
    send_telegram("✅ Bot Başladı! [FUTURES USDT] Taraması Aktif.")

    while True:
        # Mevcut saati al
        now = datetime.now()
        
        # Bir sonraki 15 dakikalık dilime kadar kalan dakikayı hesapla
        minutes_to_wait = 15 - (now.minute % 15)
        
        # Beklenecek toplam saniyeyi hesapla
        seconds_to_wait = (minutes_to_wait * 60) - now.second

        # Eğer süre 0 veya negatifse, bir sonraki 15 dakikalık dilim için bekleme süresini ayarla
        if seconds_to_wait <= 0:
            seconds_to_wait += 900 

        print(f"\n⏱ {now.strftime('%H:%M:%S')} - Bir sonraki 15 dakikalık mum kapanışı bekleniyor...")
        print(f"⏳ {seconds_to_wait} saniye bekleniyor...")
        
        # Belirlenen süre kadar bekleyerek mum kapanışını bekle
        time.sleep(seconds_to_wait)
        
        # Mum kapandığı an taramayı başlat
        print(f"\n✨ {datetime.now().strftime('%H:%M:%S')} - 15 dakikalık mum kapanışında yeni tarama başlıyor!")
        run_scan(thread_count=5)