"""
Pytest Configuration and Shared Fixtures
=========================================
This file configures pytest for the Business Data Analyzer test suite.
"""

import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

# =============================================================================
# Path Setup
# =============================================================================

# Snapshot process env BEFORE any app import can call load_dotenv().
# Keys that a local .env commonly injects; CI-provided values stay.
_DOTENV_SENSITIVE_KEYS = (
    "DB_HOST",
    "DB_PORT",
    "DB_USER",
    "DB_PASSWORD",
    "DB_NAME",
    "DB_NAME_J3SYSTEM",
    "NCX_FILE_PATH",
    "GROK_API_KEY",
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "ANTHROPIC_API_KEY",
    "API_KEY",
    "PLATFORM_API_KEYS",
    "MAGENTO_ACCESS_TOKEN",
    "CLOUDFLARE_TUNNEL_TOKEN",
    "REDIS_URL",
)
_ENV_BEFORE_APP_IMPORT = {key: os.environ.get(key) for key in _DOTENV_SENSITIVE_KEYS}


def isolate_dotenv_from_test_environ():
    """Drop keys that load_dotenv injected; keep process/CI-provided values."""
    for key in _DOTENV_SENSITIVE_KEYS:
        original = _ENV_BEFORE_APP_IMPORT.get(key)
        if original is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = original


def _install_load_dotenv_isolation():
    """Re-isolate after later load_dotenv calls (fresh src.* imports)."""
    try:
        import dotenv
        import dotenv.main
    except ImportError:
        return
    real = dotenv.load_dotenv
    if getattr(real, "_depotru_isolated", False):
        return

    def _isolated_load_dotenv(*args, **kwargs):
        result = real(*args, **kwargs)
        isolate_dotenv_from_test_environ()
        return result

    setattr(_isolated_load_dotenv, "_depotru_isolated", True)
    dotenv.load_dotenv = _isolated_load_dotenv
    dotenv.main.load_dotenv = _isolated_load_dotenv


_install_load_dotenv_isolation()

# Add src to path for imports
src_path = Path(__file__).parent.parent / "src"
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))


# Mock external dependencies before any imports from business_analyzer
# Create pymssql mock with OperationalError as a proper exception class
class MockOperationalError(Exception):
    pass


mock_pymssql = Mock()
mock_pymssql.OperationalError = MockOperationalError
sys.modules["pymssql"] = mock_pymssql

sys.modules["pyodbc"] = Mock()
sys.modules["NavicatCipher"] = Mock()
sys.modules["Crypto"] = Mock()
sys.modules["Crypto.Cipher"] = Mock()
sys.modules["Crypto.Util"] = Mock()
sys.modules["Crypto.Util.Padding"] = Mock()

# Create mock config module
mock_config = Mock()
mock_config.Config = Mock()
mock_config.Config.DB_HOST = "test-host"
mock_config.Config.DB_PORT = 1433
mock_config.Config.DB_USER = "test-user"
mock_config.Config.DB_PASSWORD = "test-password"
mock_config.Config.DB_NAME = "TestDB"
mock_config.Config.DB_NAME_J3SYSTEM = "J3System"
mock_config.Config.DB_TABLE = "test_table"
mock_config.Config.NCX_FILE_PATH = "/test/connections.ncx"
mock_config.Config.DB_LOGIN_TIMEOUT = 10
mock_config.Config.DB_TIMEOUT = 10
mock_config.Config.DB_TDS_VERSION = "7.4"
mock_config.Config.DEFAULT_LIMIT = 1000
mock_config.Config.EXCLUDED_DOCUMENT_CODES = ["XY", "AS"]
mock_config.Config.LOG_LEVEL = "INFO"  # Must be string for getattr(logging, ...)
mock_config.Config.OUTPUT_DIR = Path("/tmp")
mock_config.Config.REPORT_DPI = 300
mock_config.Config.has_direct_db_config = Mock(return_value=True)
mock_config.Config.ensure_output_dir = Mock(return_value=Path("/tmp"))
mock_config.Config.reload = Mock()
mock_config.Config._DB_SETTINGS = {
    "host": "test-host",
    "port": 1433,
    "name": "TestDB",
    "user": "test-user",
    "password": "test-password",
}

# AI package config attributes
mock_config.Config.AI_PROVIDER = "grok"
mock_config.Config.GROK_API_KEY = "xai-test-key"
mock_config.Config.OPENAI_API_KEY = "sk-test-key"
mock_config.Config.DEEPSEEK_API_KEY = "sk-test-key"
mock_config.Config.ANTHROPIC_API_KEY = "sk-ant-test-key"
mock_config.Config.OLLAMA_HOST = "http://localhost:11434"
mock_config.Config.OLLAMA_MODEL = "mistral"
mock_config.Config.DEEPSEEK_BASE_URL = "https://api.deepseek.com"
mock_config.Config.DEEPSEEK_MODEL = "deepseek-v4-flash"
mock_config.Config.HOST = "0.0.0.0"
mock_config.Config.PORT = 8084
mock_config.Config.ENABLE_AI_INSIGHTS = True
mock_config.Config.INSIGHTS_MAX_ROWS = 15
mock_config.Config.MAX_DISPLAY_ROWS = 100

# AI package module-level constants
mock_config.SUPPORTED_PROVIDERS = [
    "grok",
    "openai",
    "deepseek",
    "anthropic",
    "ollama",
]
mock_config.DEFAULT_PROVIDER = "grok"
mock_config.MAX_STACK_FRAME_DEPTH = 20
mock_config.hydrate_ai_config = Mock()
mock_config.require_env = Mock()
mock_config.get_env_or_test_default = Mock(return_value="xai-test-key")
mock_config.resolve_database_settings = Mock(
    return_value=mock_config.Config._DB_SETTINGS
)
mock_config._is_testing_env = Mock(return_value=True)

# Customer segmentation thresholds
mock_config.CustomerSegmentation = Mock()
mock_config.CustomerSegmentation.VIP_REVENUE_THRESHOLD = 500000
mock_config.CustomerSegmentation.VIP_ORDERS_THRESHOLD = 5
mock_config.CustomerSegmentation.HIGH_VALUE_THRESHOLD = 200000
mock_config.CustomerSegmentation.FREQUENT_ORDERS_THRESHOLD = 10
mock_config.CustomerSegmentation.REGULAR_REVENUE_THRESHOLD = 50000

# Inventory velocity thresholds
mock_config.InventoryConfig = Mock()
mock_config.InventoryConfig.FAST_MOVER_THRESHOLD = 5
mock_config.InventoryConfig.SLOW_MOVER_THRESHOLD = 2

# Profitability thresholds
mock_config.ProfitabilityConfig = Mock()
mock_config.ProfitabilityConfig.LOW_MARGIN_THRESHOLD = 10
mock_config.ProfitabilityConfig.STAR_PRODUCT_MARGIN = 30
mock_config.ProfitabilityConfig.CRITICAL_MARGIN = 0

# Insert the mock config into sys.modules BEFORE importing business_analyzer.
sys.modules["config"] = mock_config

# =============================================================================
# Dependency Checks
# =============================================================================


def check_dependency(module_name):
    """Check if a module is available for import."""
    try:
        __import__(module_name)
        return True
    except ImportError:
        return False


# Check for optional dependencies
HAS_PYMSSQL = check_dependency("pymssql")
HAS_VANNA = check_dependency("vanna")
HAS_MATPLOTLIB = check_dependency("matplotlib")
HAS_PANDAS = check_dependency("pandas")


# =============================================================================
# Pytest Markers
# =============================================================================


def _sanitize_real_config_secrets():
    """Wipe secret-bearing Config attrs if the unified module can be imported.

    Modules that import ``business_analyzer.core.config`` (database, db_factory,
    queries, predictive) must not see a local .env. Do not invent a configured
    DB, so ``Database()`` still fails closed (ConnectionError) the same way CI
    does without credentials.

    Skipped when pydantic-settings is missing so ``tests/test_basic.py`` can
    run in the no-dependencies workflow.
    """
    try:
        from business_analyzer.core.config import Config as real_config
    except ImportError:
        return
    real_config.DB_HOST = None
    real_config.DB_USER = None
    real_config.DB_PASSWORD = None
    real_config.GROK_API_KEY = None
    real_config.OPENAI_API_KEY = None
    real_config.DEEPSEEK_API_KEY = None
    real_config.ANTHROPIC_API_KEY = None


def _install_in_memory_default_chroma():
    """Keep tests from creating a persistent Chroma store in the repo root.

    Some scripts instantiate ``AIVanna()`` at import time with Vanna's default
    persistent path ``"."``. Tests that do not supply an explicit path/client
    are redirected to an in-memory client; explicit configurations (such as
    storage tests using ``tmp_path``) are left unchanged.
    """
    try:
        from vanna.legacy.chromadb.chromadb_vector import ChromaDB_VectorStore
    except ImportError:
        return
    current = ChromaDB_VectorStore.__init__
    if getattr(current, "_depotru_in_memory_default", False):
        return
    original = current

    def _init(self, config=None):
        config = {} if config is None else dict(config)
        if (
            not config.get("path")
            and config.get("client", "persistent") == "persistent"
        ):
            config["client"] = "in-memory"
        original(self, config=config)

    setattr(_init, "_depotru_in_memory_default", True)
    ChromaDB_VectorStore.__init__ = _init


def pytest_configure(config):
    """Register custom markers and sanitize real Config when available."""
    config.addinivalue_line("markers", "unit: Unit tests")
    config.addinivalue_line(
        "markers", "integration: Integration tests requiring database"
    )
    config.addinivalue_line("markers", "slow: Slow running tests")
    config.addinivalue_line(
        "markers", "requires_db: Tests that require database connection"
    )
    config.addinivalue_line("markers", "requires_api: Tests that require API keys")
    _install_in_memory_default_chroma()
    _sanitize_real_config_secrets()
    isolate_dotenv_from_test_environ()


# =============================================================================
# Skip Conditions
# =============================================================================

# Skip decorators for missing dependencies
requires_pymssql = pytest.mark.skipif(
    not HAS_PYMSSQL, reason="pymssql not installed (pip install pymssql)"
)

requires_vanna = pytest.mark.skipif(
    not HAS_VANNA, reason="vanna not installed (pip install vanna)"
)

requires_matplotlib = pytest.mark.skipif(
    not HAS_MATPLOTLIB, reason="matplotlib not installed (pip install matplotlib)"
)

requires_pandas = pytest.mark.skipif(
    not HAS_PANDAS, reason="pandas not installed (pip install pandas)"
)


# =============================================================================
# Shared Fixtures
# =============================================================================


@pytest.fixture(autouse=True)
def _keep_dotenv_isolated():
    """Strip .env leaks before and after every test."""
    isolate_dotenv_from_test_environ()
    yield
    isolate_dotenv_from_test_environ()


@pytest.fixture
def sample_transaction_data():
    """Sample transaction data for testing."""
    from datetime import datetime

    return [
        {
            "TotalMasIva": 116.0,
            "TotalSinIva": 100.0,
            "ValorCosto": 60.0,
            "Cantidad": 2,
            "TercerosNombres": "Customer A",
            "ArticulosNombre": "Product 1",
            "categoria": "Category 1",
            "Fecha": datetime(2025, 1, 15),
        },
        {
            "TotalMasIva": 232.0,
            "TotalSinIva": 200.0,
            "ValorCosto": 120.0,
            "Cantidad": 4,
            "TercerosNombres": "Customer A",
            "ArticulosNombre": "Product 2",
            "categoria": "Category 1",
            "Fecha": datetime(2025, 1, 16),
        },
        {
            "TotalMasIva": 174.0,
            "TotalSinIva": 150.0,
            "ValorCosto": 90.0,
            "Cantidad": 3,
            "TercerosNombres": "Customer B",
            "ArticulosNombre": "Product 1",
            "categoria": "Category 2",
            "Fecha": datetime(2025, 1, 17),
        },
    ]


@pytest.fixture
def empty_data():
    """Empty dataset for edge case testing."""
    return []


# =============================================================================
# Session Hooks
# =============================================================================


def pytest_report_header(config):
    """Add custom header to test report."""
    return [
        "Business Data Analyzer Test Suite",
        f"Python: {sys.version}",
        f"pymssql: {'✓' if HAS_PYMSSQL else '✗'}",
        f"pandas: {'✓' if HAS_PANDAS else '✗'}",
        f"matplotlib: {'✓' if HAS_MATPLOTLIB else '✗'}",
        f"vanna: {'✓' if HAS_VANNA else '✗'}",
    ]
