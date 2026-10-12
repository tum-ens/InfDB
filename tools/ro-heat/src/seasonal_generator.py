"""Apply the shared mask before EnTiSe collects or streams each result."""

from entise.constants import Keys as K  # type: ignore
from entise.core.generator import Generator  # type: ignore

from src.heating_season import mask_heating_result


class SeasonalGenerator(Generator):
    def __init__(self, heating_masks):
        super().__init__(raise_on_error=True)
        self.heating_masks = heating_masks

    def _process_object(self, obj, data):
        result = super()._process_object(obj, data)
        mask_heating_result(
            result[K.TIMESERIES]["hvac"],
            result[K.SUMMARY],
            self.heating_masks[obj["weather"]],
        )
        return result
