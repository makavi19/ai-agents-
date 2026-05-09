# /core/session_manager.py

from datetime import datetime, timedelta
from typing import Literal, Tuple
import pytz


class SessionManager:
    """
    Manages trading sessions in IST (Indian Standard Time)
    """
    
    def __init__(self):
        self.ist = pytz.timezone('Asia/Kolkata')
        self.utc = pytz.UTC
        
    def get_current_session(self) -> Literal['pre_london', 'london', 'ny_overlap', 'ny_solo', 'closed']:
        """Determine current trading phase based on IST time"""
        now_ist = datetime.now(self.ist).time()
        
        from core.config import config
        
        # Check if within trading hours
        if now_ist < config.TRADING_START_IST or now_ist > config.TRADING_END_IST:
            return 'closed'
        
        # Check sub-sessions
        if config.PRE_LONDON_IST[0] <= now_ist < config.PRE_LONDON_IST[1]:
            return 'pre_london'
        elif config.LONDON_IST[0] <= now_ist < config.LONDON_IST[1]:
            return 'london'
        elif config.NY_OVERLAP_IST[0] <= now_ist < config.NY_OVERLAP_IST[1]:
            return 'ny_overlap'
        elif config.NY_SOLO_IST[0] <= now_ist <= config.TRADING_END_IST:
            return 'ny_solo'
        
        return 'closed'
    
    def get_risk_params(self) -> dict:
        """Get risk parameters for current session"""
        from core.config import config
        session = self.get_current_session()
        
        if session == 'closed':
            return {'trading_allowed': False}
        
        return config.RISK_PROFILES.get(session, {'trading_allowed': False})
    
    def get_active_pairs(self) -> list:
        """Get pairs suitable for current session"""
        from core.config import config
        session = self.get_current_session()
        all_pairs = config.MASTER_WATCHLIST
        
        if session == 'pre_london':
            # Only most liquid, predictable pairs
            return [p for p in all_pairs 
                   if all_pairs[p]['session_bias'] == 'london_favored']
        elif session == 'london':
            # All majors
            return [p for p in all_pairs if all_pairs[p]['type'] == 'major']
        elif session == 'ny_overlap':
            # Everything including commodities
            return list(all_pairs.keys())
        else:  # ny_solo
            # No new commodities, majors only
            return [p for p in all_pairs 
                   if all_pairs[p]['type'] == 'major' and 'JPY' not in p]
    
    def time_to_close(self) -> int:
        """Minutes until 11:50 PM IST hard stop"""
        from core.config import config
        
        now = datetime.now(self.ist)
        close_time = datetime.combine(now.date(), config.TRADING_END_IST)
        close_time = self.ist.localize(close_time)
        
        if now > close_time:
            return 0
        
        return int((close_time - now).total_seconds() / 60)
    
    def time_to_next_session(self) -> Tuple[str, int]:
        """Time until next trading session starts"""
        now = datetime.now(self.ist)
        from core.config import config
        
        # Check each session start time
        sessions = [
            ('pre_london', datetime.combine(now.date(), config.PRE_LONDON_IST[0])),
            ('london', datetime.combine(now.date(), config.LONDON_IST[0])),
            ('ny_overlap', datetime.combine(now.date(), config.NY_OVERLAP_IST[0])),
        ]
        
        for name, start in sessions:
            start = self.ist.localize(start)
            if now < start:
                minutes = int((start - now).total_seconds() / 60)
                return name, minutes
        
        # Next day pre-london
        tomorrow = now.date() + timedelta(days=1)
        next_start = datetime.combine(tomorrow, config.PRE_LONDON_IST[0])
        next_start = self.ist.localize(next_start)
        minutes = int((next_start - now).total_seconds() / 60)
        return 'pre_london', minutes
    
    def is_weekend(self) -> bool:
        """Check if weekend (no trading)"""
        return datetime.now(self.ist).weekday() >= 5  # Saturday=5, Sunday=6


# Singleton instance
session_mgr = SessionManager()
