# /agents/market_dynamics/news_execution.py

from datetime import datetime, timedelta
from typing import Dict, List, Optional
from enum import Enum


class ImpactLevel(Enum):
    HIGH = 3
    MEDIUM = 2
    LOW = 1


class NewsExecution:
    """
    High-impact news filter
    Simplified version - integrate with real calendar API for production
    """
    
    HALT_EVENTS = [
        'Non-Farm Payrolls',
        'Federal Funds Rate',
        'FOMC',
        'CPI',
        'GDP',
    ]
    
    def __init__(self):
        # Mock calendar - replace with real data feed
        self.events = self._load_mock_calendar()
    
    def check_calendar(self, target_time: Optional[datetime] = None) -> Dict:
        """Check if safe to trade"""
        if target_time is None:
            target_time = datetime.utcnow()
        
        # Find relevant events in window
        window_start = target_time - timedelta(hours=1)
        window_end = target_time + timedelta(hours=2)
        
        active = [
            e for e in self.events
            if window_start <= e['time'] <= window_end
        ]
        
        for event in active:
            time_to = (event['time'] - target_time).total_seconds() / 60
            
            # High impact imminent
            if event['impact'] == ImpactLevel.HIGH:
                if abs(time_to) <= 15:
                    return {
                        'safe_to_trade': False,
                        'status': f"High impact: {event['name']}",
                        'recommendation': 'halt'
                    }
        
        return {
            'safe_to_trade': True,
            'status': 'Clear',
            'next_event_minutes': self._next_event_minutes(target_time),
            'active_events': [e['name'] for e in active]
        }
    
    def _load_mock_calendar(self) -> List[Dict]:
        """Load major known events - replace with API"""
        # First Friday NFP
        now = datetime.utcnow()
        events = []
        
        # Mock NFP for this month
        from datetime import date
        import calendar
        
        # Find first Friday
        c = calendar.Calendar()
        month_days = c.monthdayscalendar(now.year, now.month)
        friday = [week[4] for week in month_days if week[4] != 0][0]
        
        nfp_time = datetime(now.year, now.month, friday, 12, 30)  # 8:30 EST
        
        events.append({
            'time': nfp_time,
            'name': 'Non-Farm Payrolls',
            'impact': ImpactLevel.HIGH,
            'currency': 'USD'
        })
        
        return events
    
    def _next_event_minutes(self, now: datetime) -> Optional[int]:
        """Minutes to next high impact event"""
        future = [e for e in self.events if e['time'] > now and e['impact'] == ImpactLevel.HIGH]
        if not future:
            return None
        next_event = min(future, key=lambda e: e['time'])
        return int((next_event['time'] - now).total_seconds() / 60)
    
    def should_hold_position(self, position, minutes_ahead: int = 15) -> bool:
        """Check if should close before news"""
        upcoming = self._next_event_minutes(datetime.utcnow())
        
        if upcoming and upcoming <= minutes_ahead:
            if position.profit > 0:
                return True
            elif hasattr(position, 'profit') and position.profit < -5:
                return True
        
        return False