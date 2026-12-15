"""Dataset registry: config kind -> implementation (HLD §5.1)."""

from __future__ import annotations

from app.ingest import exchange_data as ex
from app.ingest import macro
from app.ingest.jobs import Dataset, JobContext
from app.ingest.option_chain import OptionChainDataset

REGISTRY: dict[str, type] = {
    "nse_fo_ban": ex.FoBanDataset,
    "nse_mwpl": ex.MwplDataset,
    "nse_symbol_change": ex.SymbolChangeDataset,
    "nse_surveillance": ex.SurveillanceDataset,
    "nse_event_calendar": ex.EventCalendarDataset,
    "nse_corp_actions": ex.CorpActionsDataset,
    "nse_participant_oi": ex.ParticipantOiDataset,
    "nse_bhavcopy": ex.BhavcopyDataset,
    "nse_fo_bhavcopy": ex.FoBhavcopyDataset,
    "nse_index_constituents": ex.IndexConstituentsDataset,
    "nse_fii_dii": ex.FiiDiiDataset,
    "nse_gift_nifty": ex.GiftNiftyDataset,
    "nse_option_chain": OptionChainDataset,
    "nsdl_fpi": macro.NsdlFpiDataset,
    "yahoo_quotes": macro.YahooQuotesDataset,
    "fred": macro.FredDataset,
    "eia": macro.EiaDataset,
    "gdelt": macro.GdeltDataset,
}


def build(ctx: JobContext) -> Dataset:
    return REGISTRY[ctx.cfg.kind](ctx)


def missing_key(settings, field: str | None) -> bool:
    if not field:
        return False
    value = getattr(settings, field, "")
    value = value.get_secret_value() if hasattr(value, "get_secret_value") else value
    return not value
