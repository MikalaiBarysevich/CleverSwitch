import dataclasses
from pathlib import Path

from .args_settings import ArgsSettings
from .edge_switch_config import EdgeSwitchConfig
from .hooks_config import HooksConfig
from .logging_config import LoggingConfig
from .swipe_switch_config import SwipeSwitchConfig


@dataclasses.dataclass(frozen=True)
class Config:
    hooks: HooksConfig
    arguments_settings: ArgsSettings
    cache_path: Path
    logging: LoggingConfig = dataclasses.field(default_factory=LoggingConfig)
    edge_switch: EdgeSwitchConfig = dataclasses.field(default_factory=EdgeSwitchConfig)
    swipe_switch: SwipeSwitchConfig = dataclasses.field(default_factory=SwipeSwitchConfig)
