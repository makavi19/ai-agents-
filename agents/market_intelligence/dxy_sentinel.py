# /agents/market_intelligence/dxy_sentinel.py

import pandas as pd
import numpy as np
from typing import Dict, Literal
from core.session_manager import session_mgr
from core.config import config


class DXYSentinel:
    """
    Monitors USD strength via DXY proxy
    Generates directional bias for the 9 pairs
    """
    
    def __init__(self):
        self.dxy_symbol = "USDX-JUN26"  # Proxy - invert for DXY direction
        # Or use actual DXY if your broker offers it
        
    def analyze(self, dxy_4h: pd.DataFrame, dxy_1h: pd.DataFrame) -> Dict:
        """
        Analyze DXY structure for directional bias
        Returns bias for all 9 pairs
        """
        session = session_mgr.get_current_session()
        
        # Analyze 4H trend (dominant)
        trend_4h = self._analyze_structure(dxy_4h, '4H')
        
        # Analyze 1H alignment
        trend_1h = self._analyze_structure(dxy_1h, '1H')
        
        # Calculate strength
        bias_strength = 0
        if trend_4h['direction'] == trend_1h['direction']:
            bias_strength = 70 + (trend_4h['quality'] + trend_1h['quality']) / 2
            direction = trend_4h['direction']
        else:
            # Conflicting - neutral with caution
            bias_strength = 40
            direction = 'neutral'
        
        # Session modifier
        if session == 'ny_solo' and bias_strength > 60:
            bias_strength -= 15
        
        # Map to pair directions (DXY inverse correlation for EURUSD proxy)
        # If DXY proxy (EURUSD) bullish → actual DXY is bearish
        inverse_pairs = [p for p in config.MASTER_WATCHLIST 
                        if config.MASTER_WATCHLIST[p]['dxy_correlation'] < -0.5]
        direct_pairs = [p for p in config.MASTER_WATCHLIST 
                       if config.MASTER_WATCHLIST[p]['dxy_correlation'] > 0.5]
        
        # EURUSD proxy is inverse to actual DXY
        dxy_direction = 'bearish' if direction == 'bullish' else 'bullish' if direction == 'bearish' else 'neutral'
        
        return {
            'dxy_direction': dxy_direction,
            'proxy_direction': direction,  # EURUSD direction
            'strength': bias_strength,
            'key_level': trend_4h['key_level'],
            'valid_until_bars': self._calculate_validity(session),
            
            'pair_directions': {
                **{p: 'sell' if dxy_direction == 'bullish' else 'buy' 
                   for p in inverse_pairs},
                **{p: 'buy' if dxy_direction == 'bullish' else 'sell'
                   for p in direct_pairs}
            },
            
            'setup_grade': 'A' if bias_strength >= 80 else 'B' if bias_strength >= 60 else 'C',
            'trade_recommendation': bias_strength >= 60
        }
    
    def _analyze_structure(self, df: pd.DataFrame, tf: str) -> Dict:
        """ICT Market Structure analysis"""
        if len(df) < 20:
            return {'direction': 'neutral', 'quality': 0, 'key_level': df['close'].iloc[-1]}
        
        # Find swing points
        highs = df['high'].values
        lows = df['low'].values
        
        # Recent 10 bars for MSS detection
        recent = df.tail(10)
        
        # MSS detection
        prev_high = df['high'].iloc[-15:-5].max()
        prev_low = df['low'].iloc[-15:-5].min()
        
        current_close = df['close'].iloc[-1]
        
        bullish_mss = current_close > prev_high and df['close'].iloc[-5] > df['high'].iloc[-6]
        bearish_mss = current_close < prev_low and df['close'].iloc[-5] < df['low'].iloc[-6]
        
        # Find Order Block level
        if bullish_mss:
            # Last bearish candle before MSS
            for i in range(-5, -15, -1):
                if df['close'].iloc[i] < df['open'].iloc[i]:
                    return {
                        'direction': 'bullish',
                        'quality': 75,
                        'key_level': df['low'].iloc[i],
                        'mss_index': i
                    }
        
        if bearish_mss:
            for i in range(-5, -15, -1):
                if df['close'].iloc[i] > df['open'].iloc[i]:
                    return {
                        'direction': 'bearish',
                        'quality': 75,
                        'key_level': df['high'].iloc[i],
                        'mss_index': i
                    }
        
        # No clear MSS - use trend
        ema_fast = df['close'].ewm(span=8).mean().iloc[-1]
        ema_slow = df['close'].ewm(span=21).mean().iloc[-1]
        
        if ema_fast > ema_slow:
            return {'direction': 'bullish', 'quality': 50, 'key_level': ema_slow}
        else:
            return {'direction': 'bearish', 'quality': 50, 'key_level': ema_slow}
    
    def _calculate_validity(self, session: str) -> int:
        """How long this bias remains valid (in bars)"""
        validity = {'pre_london': 4, 'london': 8, 'ny_overlap': 6, 'ny_solo': 2}
        return validity.get(session, 2)
