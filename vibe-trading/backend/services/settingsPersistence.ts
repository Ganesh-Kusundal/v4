import {
  applyProviderApiKeyOverrides,
  channelState,
  customProviders,
  applyLlmUsageData,
  dataSourceSettingsState,
  getProviderApiKeyOverrides,
  llmUsageState,
  llmSettingsState,
} from "./state.ts";
import { entityPersistence } from "./entityPersistence.ts";

/**
 * Settings persistence (spec 0007 P3): LLM settings, provider keys, custom
 * providers, data-source settings and channel configuration live in core
 * `settings` entities. The in-memory state objects remain the working cache;
 * reads never expose raw provider keys (the snapshot masks them).
 */

const KIND = "settings";

function applyLlmData(data: Record<string, unknown>): void {
  if (typeof data.provider === "string" && llmSettingsState.providers.some((p) => p.name === data.provider)) {
    llmSettingsState.provider = data.provider;
  }
  if (typeof data.model_name === "string" && data.model_name.trim()) {
    llmSettingsState.model_name = data.model_name;
  }
  if (typeof data.base_url === "string" && data.base_url.trim()) {
    llmSettingsState.base_url = data.base_url;
  }
  if (typeof data.temperature === "number" && Number.isFinite(data.temperature)) {
    llmSettingsState.temperature = data.temperature;
  }
  if (typeof data.timeout_seconds === "number" && Number.isFinite(data.timeout_seconds)) {
    llmSettingsState.timeout_seconds = data.timeout_seconds;
  }
  if (typeof data.max_retries === "number" && Number.isFinite(data.max_retries)) {
    llmSettingsState.max_retries = data.max_retries;
  }
  if (typeof data.reasoning_effort === "string" && data.reasoning_effort.trim()) {
    llmSettingsState.reasoning_effort = data.reasoning_effort;
  }
}

function applyProviderKeysData(data: Record<string, unknown>): void {
  const keys = data.keys;
  if (keys && typeof keys === "object" && !Array.isArray(keys)) {
    applyProviderApiKeyOverrides(keys as Record<string, unknown>);
  }
}

function applyCustomProvidersData(data: Record<string, unknown>): void {
  if (!Array.isArray(data.providers)) return;
  const rows = data.providers.filter(
    (p): p is Record<string, unknown> => typeof p === "object" && p !== null,
  );
  customProviders.length = 0;
  customProviders.push(...rows);
}

function applyDataSourcesData(data: Record<string, unknown>): void {
  if (
    Array.isArray(data.gildata_features) &&
    data.gildata_features.every((f) => typeof f === "string")
  ) {
    dataSourceSettingsState.gildata_features = data.gildata_features;
  }
}

function applyChannelsData(data: Record<string, unknown>): void {
  const channels = data.channels;
  if (!channels || typeof channels !== "object" || Array.isArray(channels)) return;
  for (const [name, cfg] of Object.entries(channels as Record<string, unknown>)) {
    const target = (channelState.channels as Record<string, unknown>)[name];
    if (target && typeof target === "object" && cfg && typeof cfg === "object") {
      Object.assign(target as Record<string, unknown>, cfg as Record<string, unknown>);
    }
  }
  // Runtime flags are process-local, never restored as running.
  channelState.running = false;
}

const APPLIERS: Record<string, (data: Record<string, unknown>) => void> = {
  usage: applyLlmUsageData,
  llm: applyLlmData,
  provider_keys: applyProviderKeysData,
  custom_providers: applyCustomProvidersData,
  data_sources: applyDataSourcesData,
  channels: applyChannelsData,
};

function adoptSettings(entityId: string, data: Record<string, unknown>): void {
  APPLIERS[entityId]?.(data);
}

export function persistLlmSettings(): void {
  entityPersistence.enqueuePut(
    KIND,
    "llm",
    {
      provider: llmSettingsState.provider,
      model_name: llmSettingsState.model_name,
      base_url: llmSettingsState.base_url,
      temperature: llmSettingsState.temperature,
      timeout_seconds: llmSettingsState.timeout_seconds,
      max_retries: llmSettingsState.max_retries,
      reasoning_effort: llmSettingsState.reasoning_effort,
    },
    (_kind, id, remote) => {
      if (remote) adoptSettings(id, remote.data);
    },
  );
}

export function persistProviderKeys(): void {
  entityPersistence.enqueuePut(
    KIND,
    "provider_keys",
    { keys: getProviderApiKeyOverrides() },
    (_kind, id, remote) => {
      if (remote) adoptSettings(id, remote.data);
    },
  );
}

export function persistCustomProviders(): void {
  entityPersistence.enqueuePut(
    KIND,
    "custom_providers",
    { providers: customProviders },
    (_kind, id, remote) => {
      if (remote) adoptSettings(id, remote.data);
    },
  );
}

export function persistDataSourceSettings(): void {
  entityPersistence.enqueuePut(
    KIND,
    "data_sources",
    { gildata_features: [...dataSourceSettingsState.gildata_features] },
    (_kind, id, remote) => {
      if (remote) adoptSettings(id, remote.data);
    },
  );
}

export function persistChannelSettings(): void {
  entityPersistence.enqueuePut(
    KIND,
    "channels",
    { channels: channelState.channels },
    (_kind, id, remote) => {
      if (remote) adoptSettings(id, remote.data);
    },
  );
}

export function persistUsageCounters(): void {
  entityPersistence.enqueuePut(
    KIND,
    "usage",
    { ...llmUsageState },
    (_kind, id, remote) => {
      if (remote) adoptSettings(id, remote.data);
    },
  );
}

/** Hydrate every settings family from core. Returns the row count. */
export async function hydrateSettingsFromCore(): Promise<number> {
  const rows = await entityPersistence.hydrate(KIND);
  if (!rows) return 0;
  for (const row of rows) {
    adoptSettings(row.entity_id, row.data);
  }
  return rows.length;
}
