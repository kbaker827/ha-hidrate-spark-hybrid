"""Set-up: a bottle found over Bluetooth, a HidrateSpark account, or both."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from . import protocol as p
from .cloud import CloudAuthError, CloudError, HidrateCloud
from .const import (
    CONF_ADDRESS,
    CONF_BED_TIME,
    CONF_BLE_INTERVAL,
    CONF_BOTTLE_ML,
    CONF_CLOUD_INTERVAL,
    CONF_GOAL_GLOW,
    CONF_INSTALLATION_ID,
    CONF_LOCAL_NAME,
    CONF_MODE,
    CONF_PUSH_TOTALS,
    CONF_REMINDER_ALWAYS,
    CONF_REMINDER_INTERVAL,
    CONF_REMINDER_STYLE,
    CONF_REMINDERS,
    CONF_SESSION_TOKEN,
    CONF_UPLOAD,
    CONF_USER_ID,
    CONF_WAKE_TIME,
    DEFAULT_BED_TIME,
    DEFAULT_BLE_INTERVAL,
    DEFAULT_BOTTLE_ML,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_PUSH_TOTALS,
    DEFAULT_REMINDER_INTERVAL,
    DEFAULT_REMINDER_STYLE,
    DEFAULT_WAKE_TIME,
    DOMAIN,
    MAX_INTERVAL,
    MIN_INTERVAL,
    MODE_BLUETOOTH,
    MODE_CLOUD,
    MODE_HYBRID,
)

_LOGGER = logging.getLogger(__name__)

BOTTLE_SIZES_HINT = "621 = 21 oz PRO/Steel, 591 = 20 oz, 946 = 32 oz"


def _is_bottle(info: BluetoothServiceInfoBleak) -> bool:
    uuids = {u.lower() for u in info.service_uuids}
    name = (info.name or "").split("\x00", 1)[0]
    return p.SERVICE_REF in uuids or bool(p.LOCAL_NAME_RE.match(name))


def _clean_name(name: str | None) -> str:
    return (name or "").split("\x00", 1)[0].strip()


def _bottle_size_schema(default: float = DEFAULT_BOTTLE_ML) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_BOTTLE_ML, default=default): NumberSelector(
                NumberSelectorConfig(
                    min=200,
                    max=2000,
                    step=1,
                    unit_of_measurement="mL",
                    mode=NumberSelectorMode.BOX,
                )
            )
        }
    )


CLOUD_KEYS = frozenset(
    {
        CONF_USERNAME,
        CONF_PASSWORD,
        CONF_USER_ID,
        CONF_SESSION_TOKEN,
        CONF_INSTALLATION_ID,
    }
)

CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


class HidrateConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, BluetoothServiceInfoBleak] = {}
        self._bottle_ml: float = DEFAULT_BOTTLE_ML

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return HidrateOptionsFlow()

    # -- helpers ----------------------------------------------------------

    async def _async_check_cloud(
        self, user_input: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        cloud = HidrateCloud(
            async_get_clientsession(self.hass),
            user_input[CONF_USERNAME],
            user_input[CONF_PASSWORD],
        )
        try:
            user_id = await cloud.async_login()
        except CloudAuthError:
            return None, {"base": "invalid_auth"}
        except CloudError:
            return None, {"base": "cannot_connect"}
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error logging in to HidrateSpark")
            return None, {"base": "unknown"}
        return {
            CONF_USERNAME: user_input[CONF_USERNAME],
            CONF_PASSWORD: user_input[CONF_PASSWORD],
            CONF_USER_ID: user_id,
            CONF_SESSION_TOKEN: cloud.session_token,
            CONF_INSTALLATION_ID: cloud.installation_id,
        }, {}

    def _bottle_data(self) -> dict[str, Any]:
        assert self._discovery is not None
        return {
            CONF_ADDRESS: self._discovery.address,
            CONF_LOCAL_NAME: _clean_name(self._discovery.name),
        }

    def _bottle_title(self) -> str:
        assert self._discovery is not None
        return f"HidrateSpark {_clean_name(self._discovery.name) or self._discovery.address}"

    # -- Bluetooth discovery ------------------------------------------------

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        # A bottle can change address; match configured bottles by name too.
        name = _clean_name(discovery_info.name)
        if name and not p.LOCAL_NAME_RE.match(name):
            # e.g. the "H2O…" second identity some bottles advertise
            return self.async_abort(reason="not_supported")
        for entry in self._async_current_entries(include_ignore=False):
            if name and entry.data.get(CONF_LOCAL_NAME) == name:
                return self.async_abort(reason="already_configured")
        self._discovery = discovery_info
        self.context["title_placeholders"] = {
            "name": _clean_name(discovery_info.name) or discovery_info.address
        }
        return await self.async_step_bottle_size()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="user", menu_options=["pick_bottle", "cloud_only"]
        )

    async def async_step_pick_bottle(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._discovery = self._discovered[user_input[CONF_ADDRESS]]
            await self.async_set_unique_id(
                self._discovery.address, raise_on_progress=False
            )
            self._abort_if_unique_id_configured()
            return await self.async_step_bottle_size()

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address not in configured and _is_bottle(info):
                self._discovered[info.address] = info
        if not self._discovered:
            return self.async_abort(reason="no_bottles_found")
        return self.async_show_form(
            step_id="pick_bottle",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {
                            a: f"{_clean_name(i.name) or 'Bottle'} ({a})"
                            for a, i in self._discovered.items()
                        }
                    )
                }
            ),
        )

    async def async_step_bottle_size(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._bottle_ml = float(user_input[CONF_BOTTLE_ML])
            return await self.async_step_add_cloud()
        return self.async_show_form(
            step_id="bottle_size",
            data_schema=_bottle_size_schema(),
            description_placeholders={
                "name": self.context.get("title_placeholders", {}).get("name", ""),
                "sizes": BOTTLE_SIZES_HINT,
            },
        )

    async def async_step_add_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="add_cloud", menu_options=["cloud_hybrid", "finish_bluetooth"]
        )

    async def async_step_finish_bluetooth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_create_entry(
            title=self._bottle_title(),
            data={CONF_MODE: MODE_BLUETOOTH, **self._bottle_data()},
            options={CONF_BOTTLE_ML: self._bottle_ml},
        )

    async def async_step_cloud_hybrid(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            creds, errors = await self._async_check_cloud(user_input)
            if creds:
                return self.async_create_entry(
                    title=self._bottle_title(),
                    data={CONF_MODE: MODE_HYBRID, **self._bottle_data(), **creds},
                    options={CONF_BOTTLE_ML: self._bottle_ml, CONF_UPLOAD: True},
                )
        return self.async_show_form(
            step_id="cloud_hybrid", data_schema=CREDENTIALS_SCHEMA, errors=errors
        )

    async def async_step_cloud_only(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            creds, errors = await self._async_check_cloud(user_input)
            if creds:
                await self.async_set_unique_id(f"cloud-{creds[CONF_USER_ID]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"HidrateSpark ({user_input[CONF_USERNAME]})",
                    data={CONF_MODE: MODE_CLOUD, **creds},
                )
        return self.async_show_form(
            step_id="cloud_only", data_schema=CREDENTIALS_SCHEMA, errors=errors
        )

    # -- reauth -------------------------------------------------------------

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            creds, errors = await self._async_check_cloud(user_input)
            if creds:
                known = entry.data.get(CONF_USER_ID)
                if known and creds[CONF_USER_ID] != known:
                    # Another account would silently mix someone else's sips in.
                    return self.async_abort(reason="wrong_account")
                return self.async_update_reload_and_abort(entry, data_updates=creds)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                CREDENTIALS_SCHEMA, {CONF_USERNAME: entry.data.get(CONF_USERNAME)}
            ),
            errors=errors,
        )

    # -- reconfigure: add, change or remove the HidrateSpark account ---------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._get_reconfigure_entry().data[CONF_MODE] == MODE_HYBRID:
            return self.async_show_menu(
                step_id="reconfigure",
                menu_options=["reconfigure_account", "reconfigure_remove_cloud"],
            )
        return await self.async_step_reconfigure_account()

    async def async_step_reconfigure_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in again, or add an account to a Bluetooth-only bottle (hybrid)."""
        entry = self._get_reconfigure_entry()
        mode = entry.data[CONF_MODE]
        errors: dict[str, str] = {}
        if user_input is not None:
            creds, errors = await self._async_check_cloud(user_input)
            if creds:
                known = entry.data.get(CONF_USER_ID)
                if known and creds[CONF_USER_ID] != known:
                    return self.async_abort(reason="wrong_account")
                new_mode = MODE_CLOUD if mode == MODE_CLOUD else MODE_HYBRID
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_MODE: new_mode, **creds}
                )
        return self.async_show_form(
            step_id="reconfigure_account",
            data_schema=self.add_suggested_values_to_schema(
                CREDENTIALS_SCHEMA, {CONF_USERNAME: entry.data.get(CONF_USERNAME)}
            ),
            errors=errors,
        )

    async def async_step_reconfigure_remove_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Hybrid back to Bluetooth only. Sips already read are kept."""
        entry = self._get_reconfigure_entry()
        data = {k: v for k, v in entry.data.items() if k not in CLOUD_KEYS}
        data[CONF_MODE] = MODE_BLUETOOTH
        return self.async_update_reload_and_abort(entry, data=data)


class HidrateOptionsFlow(OptionsFlow):
    """Bottle size, sync timing, your day, and glow reminders."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        mode = self.config_entry.data[CONF_MODE]
        has_bottle = mode in (MODE_BLUETOOTH, MODE_HYBRID)
        has_cloud = mode in (MODE_CLOUD, MODE_HYBRID)
        if user_input is not None:
            # Sections nest their fields; options are stored flat.
            flat: dict[str, Any] = {}
            for key, value in user_input.items():
                if isinstance(value, dict):
                    flat.update(value)
                else:
                    flat[key] = value
            return self.async_create_entry(data=flat)

        o = self.config_entry.options

        def number(
            minimum: int, maximum: int, unit: str, step: int = 1
        ) -> NumberSelector:
            return NumberSelector(
                NumberSelectorConfig(
                    min=minimum,
                    max=maximum,
                    step=step,
                    unit_of_measurement=unit,
                    mode=NumberSelectorMode.BOX,
                )
            )

        fields: dict[Any, Any] = {}
        if has_bottle:
            fields[
                vol.Required(
                    CONF_BOTTLE_ML, default=o.get(CONF_BOTTLE_ML, DEFAULT_BOTTLE_ML)
                )
            ] = number(200, 2000, "mL")
            fields[
                vol.Required(
                    CONF_BLE_INTERVAL,
                    default=o.get(CONF_BLE_INTERVAL, DEFAULT_BLE_INTERVAL),
                )
            ] = number(MIN_INTERVAL, MAX_INTERVAL, "min")
            fields[
                vol.Required(
                    CONF_PUSH_TOTALS,
                    default=o.get(CONF_PUSH_TOTALS, DEFAULT_PUSH_TOTALS),
                )
            ] = bool
        if has_cloud:
            fields[
                vol.Required(
                    CONF_CLOUD_INTERVAL,
                    default=o.get(CONF_CLOUD_INTERVAL, DEFAULT_CLOUD_INTERVAL),
                )
            ] = number(MIN_INTERVAL, MAX_INTERVAL, "min")
            fields[vol.Required(CONF_UPLOAD, default=o.get(CONF_UPLOAD, True))] = bool

        # Your day: used for "Behind pace", and for reminder times.
        fields[vol.Required("day")] = section(
            vol.Schema(
                {
                    vol.Required(
                        CONF_WAKE_TIME, default=o.get(CONF_WAKE_TIME, DEFAULT_WAKE_TIME)
                    ): TimeSelector(),
                    vol.Required(
                        CONF_BED_TIME, default=o.get(CONF_BED_TIME, DEFAULT_BED_TIME)
                    ): TimeSelector(),
                }
            ),
            {"collapsed": False},
        )
        if has_bottle:
            fields[vol.Required("glow_reminders")] = section(
                vol.Schema(
                    {
                        vol.Required(
                            CONF_REMINDERS, default=o.get(CONF_REMINDERS, False)
                        ): bool,
                        vol.Required(
                            CONF_REMINDER_INTERVAL,
                            default=o.get(
                                CONF_REMINDER_INTERVAL, DEFAULT_REMINDER_INTERVAL
                            ),
                        ): number(30, 240, "min", 15),
                        vol.Required(
                            CONF_REMINDER_STYLE,
                            default=o.get(CONF_REMINDER_STYLE, DEFAULT_REMINDER_STYLE),
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=list(p.GLOW_STYLES),
                                translation_key="glow_style",
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Required(
                            CONF_REMINDER_ALWAYS,
                            default=o.get(CONF_REMINDER_ALWAYS, False),
                        ): bool,
                        vol.Required(
                            CONF_GOAL_GLOW, default=o.get(CONF_GOAL_GLOW, True)
                        ): bool,
                    }
                ),
                {"collapsed": not o.get(CONF_REMINDERS, False)},
            )
        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields))
