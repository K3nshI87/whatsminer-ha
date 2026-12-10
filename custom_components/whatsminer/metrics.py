"""Parse the HTTP firmware API without depending on Home Assistant."""
from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import fmean
from typing import Any


def number(value: Any) -> float | None:
    """Reject absent, boolean and nonfinite readings; preserve real zeroes."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def text(value: Any) -> str | None:
    """Firmware metadata is optional, but must be safe to use as text."""
    return value.strip() if isinstance(value, str) and value.strip() else None


@dataclass(frozen=True)
class BoardTemperature:
    minimum: float | None
    maximum: float | None


@dataclass(frozen=True)
class MinerError:
    code: str
    reason: str | None
    timestamp: str | None


def positive_integer(value: Any) -> int | None:
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdecimal():
        result = int(value.strip())
        return result if result > 0 else None
    return None


@dataclass(frozen=True)
class TuningProfile:
    power: int
    rate: float | None
    freq: float | None


def parse_profiles(payload: Any) -> tuple[TuningProfile, ...] | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("profiles"), list):
        return None
    profiles = {}
    for row in payload["profiles"]:
        if not isinstance(row, dict) or (power := positive_integer(row.get("power"))) is None:
            return None
        if power in profiles:
            return None
        profiles[power] = TuningProfile(power, number(row.get("rate")), number(row.get("freq")))
    return tuple(profiles[power] for power in sorted(profiles))


def parse_profile_power(payload: Any, profile_type: int = 0) -> int | None:
    """Read the profile identifier only for the requested, confirmed mode."""
    if type(profile_type) is not int or profile_type not in (0, 1) or not isinstance(payload, dict):
        return None
    mode = payload.get("type")
    if not ((type(mode) is int and mode == profile_type)
            or (isinstance(mode, str) and mode.strip() == str(profile_type))):
        return None
    return positive_integer(payload.get("power"))


def parse_errors(payload: Any) -> tuple[MinerError, ...] | None:
    """Keep only error details; None means unreadable, () means no errors."""
    if not isinstance(payload, dict) or not isinstance(payload.get("error-code"), list):
        return None
    errors = []
    for row in payload["error-code"]:
        if not isinstance(row, dict):
            return None
        codes = [key for key in row if isinstance(key, str) and key.isascii() and key.isdecimal()]
        if not codes:
            return None
        for code in codes:
            errors.append(MinerError(code, text(row.get("reason")), text(row[code])))
    return tuple(errors)


@dataclass(frozen=True)
class MinerData:
    status: str | None
    hashrate: float | None
    rate_unit: str | None
    power: float | None
    model: str | None
    version: str | None
    mac: str | None
    boards: dict[int, BoardTemperature]
    error_details: tuple[MinerError, ...] | None = None
    profiles: tuple[TuningProfile, ...] | None = None
    profile_power: int | None = None
    profile_hashrate_power: int | None = None

    @property
    def errors(self) -> str | None:
        """Fit the HA state limit; full descriptions remain in attributes."""
        if self.error_details is None:
            return None
        if not self.error_details:
            return "Ошибок нет"
        summary = "; ".join(
            f"{error.code}: {error.reason}" if error.reason else error.code
            for error in self.error_details
        )
        return summary if len(summary) <= 255 else summary[:252] + "..."

    @property
    def average_minimum_temperature(self) -> float | None:
        """Average the board minima, giving each reporting board equal weight."""
        values = [board.minimum for board in self.boards.values() if board.minimum is not None]
        return fmean(values) if values else None

    @property
    def average_maximum_temperature(self) -> float | None:
        """Average the board maxima; empty boards do not contribute a zero."""
        values = [board.maximum for board in self.boards.values() if board.maximum is not None]
        return fmean(values) if values else None


def parse_metrics(info: dict, temperatures: dict, errors: dict | None = None,
                  profiles: dict | None = None, profile_state: dict | None = None) -> MinerData:
    """Rows in values are chains 0..N, matching chain_info.id in this API."""
    if not isinstance(info, dict) or not isinstance(temperatures, dict):
        raise ValueError("API responses must be JSON objects")
    if not isinstance(info.get("miner_status"), str):
        raise ValueError("Missing miner_status in /info_app")
    rows = temperatures.get("values")
    if not isinstance(rows, list) or any(not isinstance(row, list) for row in rows):
        raise ValueError("Missing temperature arrays in /get_chip_temps")
    boards = {}
    for index, row in enumerate(rows):
        values = [value for raw in row if (value := number(raw)) is not None]
        boards[index] = BoardTemperature(
            min(values) if values else None, max(values) if values else None
        )
    network = info.get("network_info") or {}
    return MinerData(
        status=info["miner_status"],
        hashrate=number(info.get("real_hash_rate")),
        rate_unit=text(info.get("rate_unit")),
        power=number(info.get("power")),
        model=text(info.get("miner_type")),
        version=text(info.get("version")),
        mac=text(network.get("macaddr")) if isinstance(network, dict) else None,
        boards=boards,
        error_details=parse_errors(errors),
        profiles=parse_profiles(profiles),
        profile_power=parse_profile_power(profile_state),
        profile_hashrate_power=parse_profile_power(profile_state, 1),
    )
