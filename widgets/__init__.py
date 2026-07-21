ICON = "icons/nepse_logo.svg"
BACKGROUND = "#1D9E75"

# Core widgets (kept minimal)
from .ow_glance import OWGlance
from .ow_duckdb_manager import OWDuckDBManager
from .ow_duckdb_updater import OWDuckDBUpdater
from .ow_duckdb_query import OWDuckDBQuery
from .ow_features_manager import OWFeaturesManager
from .ow_live_playground import OWLivePlayground
from .ow_market_participation_snr import OWMarketParticipationSNR
from .ow_market_flow_analyzer import OWMarketFlowAnalyzer

# Note: Several heavy analysis widgets were intentionally removed to keep
# the addon focused on essential data access and lightweight exploration.
