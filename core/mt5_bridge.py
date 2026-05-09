# /core/mt5_bridge.py

import MetaTrader5 as mt5
import pandas as pd
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Literal, Tuple
from dataclasses import dataclass
import logging
import time

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('MT5Bridge')


@dataclass
class OrderResult:
    success: bool
    ticket: Optional[int] = None
    price: Optional[float] = None
    slippage: Optional[float] = None
    error: Optional[str] = None
    order_type: Optional[str] = None
    volume_actual: Optional[float] = None
    time_executed: Optional[datetime] = None


@dataclass
class PositionInfo:
    ticket: int
    symbol: str
    direction: str
    volume: float
    open_price: float
    current_price: float
    sl: float
    tp: float
    profit: float
    swap: float
    commission: float
    open_time: datetime
    magic: int


class MT5Bridge:
    """
    Production-grade MT5 connection with auto-reconnect,
    symbol normalization, and order validation.
    """
    
    # Broker-specific symbol mappings (add yours)
    SYMBOL_MAP = {
        'EURUSD': 'EURUSD',
        'GBPUSD': 'GBPUSD',
        'AUDUSD': 'AUDUSD',
        'NZDUSD': 'NZDUSD',
        'USDJPY': 'USDJPY',
        'USDCAD': 'USDCAD',
        'USDCHF': 'USDCHF',
        'XAUUSD': 'GOLD',
        'XAGUSD': 'SILVER',
    }
    
    # Contract specifications cache
    SYMBOL_SPECS: Dict[str, dict] = {}
    
    def __init__(
        self,
        account: int = None,
        password: str = None,
        server: str = None,
        path: str = None,
        magic_number: int = 987654
    ):
        self.account = account
        self.password = password
        self.server = server
        self.path = path
        self.magic_number = magic_number
        self.connected = False
        self.last_heartbeat = None
        self.connection_retries = 0
        self.max_retries = 3
        
    def connect(self) -> bool:
        """Initialize MT5 with auto-retry logic"""
        if self.connected and self._heartbeat_check():
            return True
            
        # Shutdown if stale connection
        mt5.shutdown()
        
        # Initialize with optional custom path
        init_params = {}
        if self.path:
            init_params['path'] = self.path
            
        if not mt5.initialize(**init_params):
            error = mt5.last_error()
            logger.error(f"MT5 initialization failed: {error}")
            self.connected = False
            return False
        
        # Login if credentials provided
        if self.account and self.password and self.server:
            authorized = mt5.login(
                self.account,
                password=self.password,
                server=self.server
            )
            if not authorized:
                logger.error(f"Login failed: {mt5.last_error()}")
                mt5.shutdown()
                return False
        
        self.connected = True
        self.last_heartbeat = datetime.now()
        self.connection_retries = 0
        
        # Cache symbol specifications
        self._cache_symbol_specs()
        
        account_info = mt5.account_info()
        logger.info(f"Connected: {account_info.name}, Balance: {account_info.balance}")
        return True
    
    def _heartbeat_check(self) -> bool:
        """Verify connection is alive"""
        if not self.last_heartbeat:
            return False
            
        # Check if connection stale (>30 sec)
        if datetime.now() - self.last_heartbeat > timedelta(seconds=30):
            try:
                # Lightweight check
                info = mt5.symbol_info("EURUSD")
                if info is None:
                    return False
                self.last_heartbeat = datetime.now()
                return True
            except:
                return False
        return True
    
    def _reconnect(self) -> bool:
        """Attempt reconnection with backoff"""
        self.connection_retries += 1
        if self.connection_retries > self.max_retries:
            logger.critical("Max reconnection attempts exceeded")
            raise ConnectionError("MT5 connection lost permanently")
        
        wait_time = 2 ** self.connection_retries  # Exponential backoff
        logger.warning(f"Reconnecting in {wait_time}s... (attempt {self.connection_retries})")
        time.sleep(wait_time)
        
        return self.connect()
    
    def _ensure_connected(self):
        """Decorator pattern for connection safety"""
        if not self._heartbeat_check():
            if not self._reconnect():
                raise ConnectionError("Cannot establish MT5 connection")
    
    def _cache_symbol_specs(self):
        """Pre-load contract specifications for all 9 pairs"""
        from core.config import config
        
        for std_symbol, broker_symbol in self.SYMBOL_MAP.items():
            # Ensure symbol is selected in MarketWatch
            mt5.symbol_select(broker_symbol, True)
            
            symbol_info = mt5.symbol_info(broker_symbol)
            if symbol_info:
                # Use getattr with defaults for compatibility
                self.SYMBOL_SPECS[std_symbol] = {
                    'broker_symbol': broker_symbol,
                    'digits': symbol_info.digits,
                    'point': symbol_info.point,
                    'trade_tick_size': getattr(symbol_info, 'trade_tick_size', symbol_info.point),
                    'trade_contract_size': getattr(symbol_info, 'trade_contract_size', 100000),
                    'volume_min': symbol_info.volume_min,
                    'volume_max': symbol_info.volume_max,
                    'volume_step': symbol_info.volume_step,
                    'margin_initial': getattr(symbol_info, 'margin_initial', 0),
                    'spread': symbol_info.spread,
                    'swap_long': getattr(symbol_info, 'swap_long', 0),
                    'swap_short': getattr(symbol_info, 'swap_short', 0),
                }
                logger.info(f"Cached {std_symbol}: point={symbol_info.point}, min_vol={symbol_info.volume_min}")
            else:
                logger.error(f"Symbol not found: {broker_symbol}")
    
    def _normalize_symbol(self, symbol: str) -> str:
        """Convert standard symbol to broker-specific"""
        return self.SYMBOL_MAP.get(symbol, symbol)
    
    def _get_spec(self, symbol: str) -> dict:
        """Get cached specification"""
        if symbol not in self.SYMBOL_SPECS:
            raise ValueError(f"Unknown symbol: {symbol}")
        return self.SYMBOL_SPECS[symbol]
    
    def get_account_info(self) -> dict:
        """Current account state"""
        self._ensure_connected()
        info = mt5.account_info()
        return {
            'balance': info.balance,
            'equity': info.equity,
            'margin': info.margin,
            'free_margin': info.margin_free,
            'margin_level': info.margin_level,
            'profit': info.profit,
            'currency': info.currency
        }
    
    def get_positions(self, symbol: str = None) -> List[PositionInfo]:
        """Get open positions, optionally filtered by symbol"""
        self._ensure_connected()
        
        positions = mt5.positions_get(symbol=self._normalize_symbol(symbol) if symbol else None)
        if positions is None:
            return []
        
        result = []
        for pos in positions:
            # Only our trades (magic number check)
            if pos.magic != self.magic_number:
                continue
                
            symbol_std = None
            for k, v in self.SYMBOL_MAP.items():
                if v == pos.symbol:
                    symbol_std = k
                    break
            
            result.append(PositionInfo(
                ticket=pos.ticket,
                symbol=symbol_std or pos.symbol,
                direction='BUY' if pos.type == 0 else 'SELL',
                volume=pos.volume,
                open_price=pos.price_open,
                current_price=pos.price_current,
                sl=pos.sl,
                tp=pos.tp,
                profit=pos.profit + pos.swap + pos.commission,
                swap=pos.swap,
                commission=pos.commission,
                open_time=datetime.fromtimestamp(pos.time),
                magic=pos.magic
            ))
        
        return result
    
    def get_historical_data(
        self,
        symbol: str,
        timeframe: Literal['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'],
        bars: int = 100,
        start_date: datetime = None
    ) -> pd.DataFrame:
        """Fetch OHLCV data with timezone handling"""
        self._ensure_connected()
        
        # MT5 timeframe mapping
        tf_map = {
            'M1': mt5.TIMEFRAME_M1,
            'M5': mt5.TIMEFRAME_M5,
            'M15': mt5.TIMEFRAME_M15,
            'M30': mt5.TIMEFRAME_M30,
            'H1': mt5.TIMEFRAME_H1,
            'H4': mt5.TIMEFRAME_H4,
            'D1': mt5.TIMEFRAME_D1
        }
        
        broker_symbol = self._normalize_symbol(symbol)
        mt5_tf = tf_map.get(timeframe, mt5.TIMEFRAME_M15)
        
        # Ensure symbol is selected
        mt5.symbol_select(broker_symbol, True)
        
        if start_date:
            rates = mt5.copy_rates_from(
                broker_symbol,
                mt5_tf,
                start_date,
                bars
            )
        else:
            rates = mt5.copy_rates_from_pos(
                broker_symbol,
                mt5_tf,
                0,
                bars
            )
        
        if rates is None or len(rates) == 0:
            raise DataError(f"No data for {symbol} {timeframe}: {mt5.last_error()}")
        
        df = pd.DataFrame(rates)
        df['time'] = pd.to_datetime(df['time'], unit='s')
        df.set_index('time', inplace=True)
        df.rename(columns={
            'open': 'open',
            'high': 'high',
            'low': 'low',
            'close': 'close',
            'tick_volume': 'tick_volume',
            'spread': 'spread',
            'real_volume': 'real_volume'
        }, inplace=True)
        
        return df
    
    def calculate_position_size(
        self,
        symbol: str,
        risk_amount: float,  # USD risk
        stop_pips: float
    ) -> dict:
        """Calculate lot size based on risk parameters"""
        from core.config import config
        
        spec = self._get_spec(symbol)
        
        # Get current price
        tick = mt5.symbol_info_tick(self._normalize_symbol(symbol))
        if tick is None:
            raise ValueError(f"Cannot get tick for {symbol}")
        
        # Determine pip value from config
        pair_config = config.MASTER_WATCHLIST.get(symbol, {})
        pip_size = pair_config.get('pip_value', 0.0001)
        
        # Calculate tick value
        contract_size = spec.get('trade_contract_size', 100000)
        tick_value = spec['point'] * contract_size
        ticks_at_risk = stop_pips * (pip_size / spec['point'])
        value_at_risk_per_lot = ticks_at_risk * tick_value
        
        if value_at_risk_per_lot <= 0:
            raise CalculationError("Invalid risk calculation")
        
        lots = risk_amount / value_at_risk_per_lot
        
        # Round to step
        step = spec['volume_step']
        lots = round(lots / step) * step
        
        # Enforce limits
        lots = max(spec['volume_min'], min(spec['volume_max'], lots))
        
        # Approximate margin
        margin_per_lot = 1000  # Conservative estimate
        
        return {
            'lots': round(lots, 2),
            'risk_usd': risk_amount,
            'stop_pips': stop_pips,
            'value_per_pip': value_at_risk_per_lot / stop_pips if stop_pips > 0 else 0,
            'margin_required': lots * margin_per_lot
        }
    
    def send_market_order(
        self,
        symbol: str,
        direction: Literal['BUY', 'SELL'],
        volume: float,
        sl: float,
        tp: float,
        deviation: int = 10,
        comment: str = "Agent_Trade"
    ) -> OrderResult:
        """Execute market order with full validation"""
        self._ensure_connected()
        
        spec = self._get_spec(symbol)
        broker_symbol = spec['broker_symbol']
        
        # Ensure symbol is selected in MarketWatch
        if not mt5.symbol_select(broker_symbol, True):
            return OrderResult(
                success=False,
                error="Symbol not available in Market Watch"
            )
        
        # Normalize volume
        volume = round(volume / spec['volume_step']) * spec['volume_step']
        volume = max(spec['volume_min'], min(spec['volume_max'], volume))
        
        # Get current price
        tick = mt5.symbol_info_tick(broker_symbol)
        if tick is None:
            return OrderResult(success=False, error="No tick data")
        
        price = tick.ask if direction == 'BUY' else tick.bid
        
        # Validate SL/TP distance
        min_distance = spec['spread'] * spec['point'] * 2
        
        if direction == 'BUY':
            if sl >= price - min_distance:
                return OrderResult(success=False, error="SL too close to entry")
            if tp <= price + min_distance:
                return OrderResult(success=False, error="TP too close to entry")
        else:
            if sl <= price + min_distance:
                return OrderResult(success=False, error="SL too close to entry")
            if tp >= price - min_distance:
                return OrderResult(success=False, error="TP too close to entry")
        
        # Build order
        order_type = mt5.ORDER_TYPE_BUY if direction == 'BUY' else mt5.ORDER_TYPE_SELL
        
        request = {
            'action': mt5.TRADE_ACTION_DEAL,
            'symbol': broker_symbol,
            'volume': volume,
            'type': order_type,
            'price': price,
            'sl': sl,
            'tp': tp,
            'deviation': deviation,
            'magic': self.magic_number,
            'comment': comment[:31],
            'type_time': mt5.ORDER_TIME_GTC,
            'type_filling': mt5.ORDER_FILLING_IOC,
        }
        
        # Send
        logger.info(f"Sending {direction} {volume} {symbol} @ {price}")
        result = mt5.order_send(request)
        
        if result is None:
            return OrderResult(success=False, error=f"Send failed: {mt5.last_error()}")
        
        if result.retcode != mt5.TRADE_RETCODE_DONE:
            error_msg = self._decode_retcode(result.retcode)
            logger.error(f"Order failed: {error_msg} (code: {result.retcode})")
            return OrderResult(success=False, error=error_msg, retcode=result.retcode)
        
        # Success
        logger.info(f"Order executed: #{result.order}, price: {result.price}")
        
        return OrderResult(
            success=True,
            ticket=result.order,
            price=result.price,
            slippage=abs(result.price - price) / spec['point'] if price != result.price else 0,
            volume_actual=result.volume,
            order_type=direction,
            time_executed=datetime.now()
        )
    
    def modify_position(
        self,
        ticket: int,
        new_sl: Optional[float] = None,
        new_tp: Optional[float] = None
    ) -> OrderResult:
        """Modify SL/TP of open position"""
        self._ensure_connected()
        
        position = mt5.positions_get(ticket=ticket)
        if not position:
            return OrderResult(success=False, error="Position not found")
        
        pos = position[0]
        
        request = {
            'action': mt5.TRADE_ACTION_SLTP,
            'position': ticket,
            'symbol': pos.symbol,
            'sl': new_sl if new_sl is not None else pos.sl,
            'tp': new_tp if new_tp is not None else pos.tp,
        }
        
        result = mt5.order_send(request)
        
        if result.retcode == mt5.TRADE_RETCODE_DONE:
            return OrderResult(success=True, ticket=ticket)
        else:
            return OrderResult(
                success=False,
                error=self._decode_retcode(result.retcode)
            )
    
    def close_position(self, ticket: int, percent: float = 100) -> OrderResult:
        """Close position fully or partially"""
        self._ensure_connected()
        
        position = mt5.positions_get(ticket=ticket)
        if not position:
            return OrderResult(success=False, error="Position not found")
        
        pos = position[0]
        close_volume = round(pos.volume * percent / 100, 2)
        
        # Offsetting order
        order_type = mt5.ORDER_TYPE_SELL if pos.type == 0 else mt5.ORDER_TYPE_BUY
        
        tick = mt5.symbol_info_tick(pos.symbol)
        price = tick.bid if order_type == mt5.ORDER_TYPE_SELL else tick.ask
        
        request = {
            'action': mt5.TRADE_ACTION_DEAL,
            'symbol': pos.symbol,
            'volume': close_volume,
            'type': order_type,
            'position': ticket,
            'price': price,
            'deviation': 10,
            'magic': self.magic_number,
            'comment': "Agent_Close",
        }
        
        result = mt5.order_send(request)
        
        if result.retcode == mt5.TRADE_RETCODE_DONE:
            return OrderResult(
                success=True,
                ticket=result.order,
                price=result.price,
                volume_actual=result.volume
            )
        return OrderResult(success=False, error=self._decode_retcode(result.retcode))
    
    def _decode_retcode(self, code: int) -> str:
        """Human-readable error codes"""
        errors = {
            10004: "Requote",
            10006: "Request rejected",
            10007: "Order canceled by trader",
            10008: "Order placed",
            10009: "Request completed",
            10010: "Only part of request completed",
            10011: "Request processing error",
            10012: "Request timeout",
            10013: "Invalid request",
            10014: "Invalid volume",
            10015: "Invalid price",
            10016: "Invalid stops",
            10017: "Trade disabled",
            10018: "Market closed",
            10019: "No enough money",
            10020: "Price changed",
            10021: "No quotes",
            10022: "Too many requests",
            10023: "No changes in request",
            10024: "Autotrading disabled",
            10025: "Position not found",
            10026: "Symbol not found",
        }
        return errors.get(code, f"Unknown error code: {code}")
    
    def disconnect(self):
        """Clean shutdown"""
        mt5.shutdown()
        self.connected = False
        logger.info("MT5 disconnected")
    
    def __enter__(self):
        self.connect()
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.disconnect()
        return False


class DataError(Exception):
    pass

class CalculationError(Exception):
    pass


# Singleton instance for application use
_bridge_instance: Optional[MT5Bridge] = None

def get_bridge(**kwargs) -> MT5Bridge:
    """Get or create singleton bridge"""
    global _bridge_instance
    if _bridge_instance is None or not _bridge_instance.connected:
        _bridge_instance = MT5Bridge(**kwargs)
        _bridge_instance.connect()
    return _bridge_instance