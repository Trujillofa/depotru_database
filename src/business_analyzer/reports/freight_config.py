"""Configuration and tunable constants for freight & profitability analysis.

Update tariffs, minimums, volumetric rules (400 kg/m3, 2.3x tank space factor,
21% nesting factor), benchmark percentages, or J3 fallback rules here or pass a
custom JSON/YAML file via ``--config`` to override any section without modifying
application logic.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

# Cities in Huila outside Neiva (mapped to the "Resto del Huila" tariff tier
# when ``departamento`` is missing or normalized purely from ``ciudad``).
HUILA_MUNICIPALITIES: tuple[str, ...] = (
    "ACEVEDO",
    "AGRADO",
    "AIPE",
    "ALGECIRAS",
    "ALTAMIRA",
    "BARAYA",
    "CAMPOALEGRE",
    "COLOMBIA",
    "ELIAS",
    "GARZON",
    "GIGANTE",
    "GUADALUPE",
    "HOBO",
    "IQUIRA",
    "ISNOS",
    "LA ARGENTINA",
    "LA PLATA",
    "NATAGA",
    "OPORAPA",
    "PAICOL",
    "PALERMO",
    "PALESTINA",
    "PITAL",
    "PITALITO",
    "RIVERA",
    "SALADOBLANCO",
    "SAN AGUSTIN",
    "SANTA MARIA",
    "SUAZA",
    "TARQUI",
    "TELLO",
    "TERUEL",
    "TESALIA",
    "TIMANA",
    "VILLAVIEJA",
    "YAGUARA",
)


def normalize_place_name(text: str | None) -> str:
    """Uppercase ASCII-folded city/department name stripped of punctuation."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKD", str(text))
    ascii_only = "".join(ch for ch in folded if not unicodedata.combining(ch))
    cleaned = "".join(
        ch if ch.isalnum() or ch.isspace() else " " for ch in ascii_only.upper()
    )
    return " ".join(cleaned.split())


@dataclass(frozen=True)
class DestinationTariff:
    """Recommended customer tariff and estimated carrier cost per billable ton."""

    key: str
    label: str
    aliases: tuple[str, ...]
    recommended_cop_per_ton: float
    minimum_cop: float
    carrier_probable_cop_per_ton: float
    carrier_min_cop_per_ton: float
    carrier_max_cop_per_ton: float
    is_in_official_table: bool = True


@dataclass(frozen=True)
class VolumetricConfig:
    """Rules to convert product names and SKUs into billable kg."""

    density_kg_per_m3: float = 400.0
    tank_space_factor: float = 2.3
    tank_nesting_increment: float = 0.21
    tank_max_stack: int = 10
    tank_keywords: tuple[str, ...] = (
        "TANQUE",
        "BEBEDERO",
        "COMEDERO",
        "SALADERO",
        "CISTERNA",
        "TINACO",
    )
    tank_exclude_keywords: tuple[str, ...] = (
        "CARRETILLA",
        "FLOTADOR",
        "VALVULA",
        "KIT ",
        "TAPA ",
        "ADAPTADOR",
    )
    bulky_unit_rules: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "SANITARIO": {
                "kg_per_unit": 98.4,
                "exclude": ("TUBO", "VALVULA", "KIT", "REPUESTO", "ACOPLE", "CODO"),
                "label": "Sanitario (0,246 m3 x 400 kg/m3)",
            },
            "CARRETILLA": {
                "kg_per_unit": 56.0,
                "exclude": ("LLANTA", "RUEDA", "REPUESTO", "EJE"),
                "label": "Carretilla desarmada (0,140 m3 x 400 kg/m3)",
            },
            "CIELO RASO": {
                "kg_per_unit": 6.43,
                "exclude": (),
                "label": "Lamina cielo raso PVC (0,016 m3 x 400 kg/m3)",
            },
        }
    )
    pipe_volumetric_enabled: bool = True
    pipe_min_diameter_mm: float = 100.0
    pipe_default_length_m: float = 6.0
    pipe_keywords: tuple[str, ...] = (
        "TUBO NOVAFORT",
        "TUBO SANITARIO",
        "TUBO ALCANTARILLADO",
    )
    long_item_min_fee_cop: float = 95000.0
    long_item_patterns: tuple[str, ...] = (
        "PERFIL ENTREPISO",
        "MALLA ELECTROSOLDADA",
        "BARRA CORRUGADA",
        "X 6 MTS",
        "X 6MTS",
        "6 MTS",
        "7 MTS",
        "8 MTS",
        "10 MTS",
        "12 MTS",
        "TUBO NOVAFORT",
        "TUBO SANITARIO",
        "TUBO PRESION",
        "TUBO UP",
        "TUBO CUADRADO",
        "TUBO RECTANGULAR",
        "TUBO CERRAMIENTO",
    )


@dataclass(frozen=True)
class FreightBenchmarkConfig:
    """Commercial, ERP reconciliation, and data-quality parameters."""

    sales_benchmark_pct: float = 0.04
    freight_sku_prefixes: tuple[str, ...] = ("008050", "011001")
    freight_name_keywords: tuple[str, ...] = ("TRANSPORTE", "FLETE")
    j3_unit_price_rule: bool = True
    low_value_per_kg_threshold_cop: float = 700.0
    anomaly_min_physical_kg: float = 100.0


@dataclass(frozen=True)
class FreightAnalysisConfig:
    """Complete parameter bundle for the freight & profitability report."""

    tariffs: tuple[DestinationTariff, ...]
    fallback_tariff: DestinationTariff
    volumetric: VolumetricConfig = field(default_factory=VolumetricConfig)
    benchmark: FreightBenchmarkConfig = field(default_factory=FreightBenchmarkConfig)
    min_margin_alert_pct: float = 16.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize configuration as plain JSON-friendly dictionary."""
        return asdict(self)


def default_tariffs() -> tuple[DestinationTariff, ...]:
    """Canonical destination tariff table (Neiva -> Huila / Caqueta)."""
    return (
        DestinationTariff(
            key="NEIVA",
            label="Neiva urbana",
            aliases=("NEIVA", "NEIVA HUILA", "NEIVA HUI"),
            recommended_cop_per_ton=45000.0,
            minimum_cop=25000.0,
            carrier_probable_cop_per_ton=45000.0,
            carrier_min_cop_per_ton=35000.0,
            carrier_max_cop_per_ton=50000.0,
        ),
        DestinationTariff(
            key="RESTO_HUILA",
            label="Resto del Huila",
            aliases=("RESTO HUILA", "RESTO DEL HUILA") + HUILA_MUNICIPALITIES,
            recommended_cop_per_ton=85000.0,
            minimum_cop=35000.0,
            carrier_probable_cop_per_ton=85000.0,
            carrier_min_cop_per_ton=75000.0,
            carrier_max_cop_per_ton=95000.0,
        ),
        DestinationTariff(
            key="FLORENCIA",
            label="Florencia (Caqueta)",
            aliases=("FLORENCIA", "FLORENCIA CAQ", "FLORENCIA CAQUETA"),
            recommended_cop_per_ton=115000.0,
            minimum_cop=45000.0,
            carrier_probable_cop_per_ton=115000.0,
            carrier_min_cop_per_ton=100000.0,
            carrier_max_cop_per_ton=120000.0,
        ),
        DestinationTariff(
            key="EL_DONCELLO",
            label="El Doncello (Caqueta)",
            aliases=("EL DONCELLO", "DONCELLO"),
            recommended_cop_per_ton=135000.0,
            minimum_cop=55000.0,
            carrier_probable_cop_per_ton=130000.0,
            carrier_min_cop_per_ton=120000.0,
            carrier_max_cop_per_ton=145000.0,
        ),
        DestinationTariff(
            key="PUERTO_RICO",
            label="Puerto Rico (Caqueta)",
            aliases=("PUERTO RICO", "PUERTO RICO CAQ", "PUERTO RICO CAQUETA"),
            recommended_cop_per_ton=145000.0,
            minimum_cop=60000.0,
            carrier_probable_cop_per_ton=135000.0,
            carrier_min_cop_per_ton=125000.0,
            carrier_max_cop_per_ton=150000.0,
        ),
        DestinationTariff(
            key="SAN_VICENTE",
            label="San Vicente del Caguan",
            aliases=(
                "SAN VICENTE DEL CAGUAN",
                "SAN VICENTE",
                "SAN VICENTE DEL CAGUAN CAQ",
            ),
            recommended_cop_per_ton=160000.0,
            minimum_cop=70000.0,
            carrier_probable_cop_per_ton=150000.0,
            carrier_min_cop_per_ton=135000.0,
            carrier_max_cop_per_ton=165000.0,
        ),
    )


def default_fallback_tariff() -> DestinationTariff:
    """Conservative floor for unmapped destinations (Florencia Caqueta floor)."""
    return DestinationTariff(
        key="FALLBACK_FLORENCIA",
        label="Piso conservador Caqueta (Florencia)",
        aliases=(),
        recommended_cop_per_ton=115000.0,
        minimum_cop=45000.0,
        carrier_probable_cop_per_ton=115000.0,
        carrier_min_cop_per_ton=100000.0,
        carrier_max_cop_per_ton=120000.0,
        is_in_official_table=False,
    )


def get_default_config() -> FreightAnalysisConfig:
    """Return default freight analysis configuration."""
    return FreightAnalysisConfig(
        tariffs=default_tariffs(),
        fallback_tariff=default_fallback_tariff(),
    )


def _tariff_from_dict(
    raw: dict[str, Any], *, official: bool = True
) -> DestinationTariff:
    return DestinationTariff(
        key=str(raw["key"]),
        label=str(raw["label"]),
        aliases=tuple(str(a) for a in raw.get("aliases", ())),
        recommended_cop_per_ton=float(raw["recommended_cop_per_ton"]),
        minimum_cop=float(raw["minimum_cop"]),
        carrier_probable_cop_per_ton=float(raw["carrier_probable_cop_per_ton"]),
        carrier_min_cop_per_ton=float(
            raw.get("carrier_min_cop_per_ton", raw["carrier_probable_cop_per_ton"])
        ),
        carrier_max_cop_per_ton=float(
            raw.get("carrier_max_cop_per_ton", raw["carrier_probable_cop_per_ton"])
        ),
        is_in_official_table=bool(raw.get("is_in_official_table", official)),
    )


def load_freight_config(path: str | Path | None = None) -> FreightAnalysisConfig:
    """Load default config optionally merged with a JSON or YAML override file."""
    base = get_default_config()
    if path is None:
        return base

    cfg_path = Path(path)
    text = cfg_path.read_text(encoding="utf-8")
    if cfg_path.suffix.lower() in {".yaml", ".yml"}:
        override = yaml.safe_load(text) or {}
    else:
        override = json.loads(text)

    if not isinstance(override, dict):
        raise ValueError(f"Config file must contain a mapping object: {cfg_path}")

    tariffs = base.tariffs
    if "tariffs" in override:
        tariffs = tuple(
            _tariff_from_dict(item, official=True) for item in override["tariffs"]
        )

    fallback = base.fallback_tariff
    if "fallback_tariff" in override:
        fallback = _tariff_from_dict(override["fallback_tariff"], official=False)

    vol = base.volumetric
    if "volumetric" in override:
        v = override["volumetric"]
        vol = VolumetricConfig(
            density_kg_per_m3=float(v.get("density_kg_per_m3", vol.density_kg_per_m3)),
            tank_space_factor=float(v.get("tank_space_factor", vol.tank_space_factor)),
            tank_nesting_increment=float(
                v.get("tank_nesting_increment", vol.tank_nesting_increment)
            ),
            tank_max_stack=int(v.get("tank_max_stack", vol.tank_max_stack)),
            tank_keywords=tuple(v.get("tank_keywords", vol.tank_keywords)),
            tank_exclude_keywords=tuple(
                v.get("tank_exclude_keywords", vol.tank_exclude_keywords)
            ),
            bulky_unit_rules=dict(v.get("bulky_unit_rules", vol.bulky_unit_rules)),
            pipe_volumetric_enabled=bool(
                v.get("pipe_volumetric_enabled", vol.pipe_volumetric_enabled)
            ),
            pipe_min_diameter_mm=float(
                v.get("pipe_min_diameter_mm", vol.pipe_min_diameter_mm)
            ),
            pipe_default_length_m=float(
                v.get("pipe_default_length_m", vol.pipe_default_length_m)
            ),
            pipe_keywords=tuple(v.get("pipe_keywords", vol.pipe_keywords)),
            long_item_min_fee_cop=float(
                v.get("long_item_min_fee_cop", vol.long_item_min_fee_cop)
            ),
            long_item_patterns=tuple(
                v.get("long_item_patterns", vol.long_item_patterns)
            ),
        )

    bench = base.benchmark
    if "benchmark" in override:
        b = override["benchmark"]
        bench = FreightBenchmarkConfig(
            sales_benchmark_pct=float(
                b.get("sales_benchmark_pct", bench.sales_benchmark_pct)
            ),
            freight_sku_prefixes=tuple(
                b.get("freight_sku_prefixes", bench.freight_sku_prefixes)
            ),
            freight_name_keywords=tuple(
                b.get("freight_name_keywords", bench.freight_name_keywords)
            ),
            j3_unit_price_rule=bool(
                b.get("j3_unit_price_rule", bench.j3_unit_price_rule)
            ),
            low_value_per_kg_threshold_cop=float(
                b.get(
                    "low_value_per_kg_threshold_cop",
                    bench.low_value_per_kg_threshold_cop,
                )
            ),
            anomaly_min_physical_kg=float(
                b.get("anomaly_min_physical_kg", bench.anomaly_min_physical_kg)
            ),
        )

    return FreightAnalysisConfig(
        tariffs=tariffs,
        fallback_tariff=fallback,
        volumetric=vol,
        benchmark=bench,
        min_margin_alert_pct=float(
            override.get("min_margin_alert_pct", base.min_margin_alert_pct)
        ),
    )
