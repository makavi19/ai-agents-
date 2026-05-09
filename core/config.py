# /core/config.py

from dataclasses import dataclass
from datetime import time
import pytz


@dataclass
class SessionConfig:
    # Timezone: IST (UTC+5:30)
    TRADING_START_IST = time(10, 30)   # 05:00 UTC
    TRADING_END_IST = time(23, 50)     # 18:20 UTC
    
    # Sub-sessions for dynamic behavior
    PRE_LONDON_IST = (time(10, 30), time(12, 30))    # 05:00-07:00 UTC
    LONDON_IST = (time(12, 30), time(17, 30))        # 07:00-12:00 UTC
    NY_OVERLAP_IST = (time(17, 30), time(21, 30))    # 12:00-16:00 UTC
    NY_SOLO_IST = (time(21, 30), time(23, 50))       # 16:00-18:20 UTC
    
    # 9 Pairs with their characteristics
    MASTER_WATCHLIST = {
        # Majors - DXY inverse correlation
        'EURUSD': {
            'type': 'major',
            'dxy_correlation': -0.92,
            'session_bias': 'london_favored',
            'pip_value': 0.0001,
            'spread_typical': 0.0001
        },
        'GBPUSD': {
            'type': 'major',
            'dxy_correlation': -0.89,
            'session_bias': 'london_favored',
            'pip_value': 0.0001,
            'spread_typical': 0.00012
        },
        'AUDUSD': {
            'type': 'major',
            'dxy_correlation': -0.85,
            'session_bias': 'ny_favored',
            'pip_value': 0.0001,
            'spread_typical': 0.00014
        },
        'NZDUSD': {
            'type': 'major',
            'dxy_correlation': -0.82,
            'session_bias': 'ny_favored',
            'pip_value': 0.0001,
            'spread_typical': 0.00016
        },
        
        # Majors - DXY positive correlation
        'USDJPY': {
            'type': 'major',
            'dxy_correlation': 0.78,
            'session_bias': 'tokyo_overlap',
            'pip_value': 0.01,
            'spread_typical': 0.008
        },
        'USDCAD': {
            'type': 'major',
            'dxy_correlation': 0.75,
            'session_bias': 'ny_favored',
            'pip_value': 0.0001,
            'spread_typical': 0.00014
        },
        'USDCHF': {
            'type': 'major',
            'dxy_correlation': 0.88,
            'session_bias': 'london_favored',
            'pip_value': 0.0001,
            'spread_typical': 0.00012
        },
        
        # Commodities - Dollar denominated
        'GOLD': {
            'type': 'commodity',
            'dxy_correlation': -0.80,
            'session_bias': 'london_ny_overlap',
            'smt_pair': 'SILVER',
            'pip_value': 0.1,
            'spread_typical': 0.25
        },
        'SILVER': {
            'type': 'commodity',
            'dxy_correlation': -0.75,
            'session_bias': 'london_ny_overlap',
            'smt_pair': 'GOLD',
            'pip_value': 0.01,
            'spread_typical': 0.02
        },
    }
    
    # Session-specific risk adjustments
    RISK_PROFILES = {
        'pre_london': {
            'max_risk_per_trade': 10,
            'max_trades': 1,
            'min_quality_score': 8,
            'size_multiplier': 0.7
        },
        'london': {
            'max_risk_per_trade': 15,
            'max_trades': 2,
            'min_quality_score': 6,
            'size_multiplier': 1.0
        },
        'ny_overlap': {
            'max_risk_per_trade': 12,
            'max_trades': 2,
            'min_quality_score': 7,
            'size_multiplier': 0.9
        },
        'ny_solo': {
            'max_risk_per_trade': 8,
            'max_trades': 1,
            'min_quality_score': 8,
            'size_multiplier': 0.6,
            'exits_only': True
        },
    }


# Global config instance
config = SessionConfig()
