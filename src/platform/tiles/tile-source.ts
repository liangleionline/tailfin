import { readTileSourceChoice, writeTileSourceChoice } from '@/platform/storage/tile-source';
import {
  PROBE_PROVIDER,
  PROBE_TILE,
  relayTileUrl,
  setTileRelay,
  upstreamTileUrl,
} from '@/world/tiles/tile-endpoint';

export type TileSourceMode = 'auto' | 'direct' | 'proxy';

export interface TileSourceChoice {
  relay: boolean;
  ts: number;
}

const PROBE_TIMEOUT_MS = 1_500;
const PROBE_TTL_MS = 86_400_000;

let mode: TileSourceMode = 'auto';

function injectedMode(): TileSourceMode {
  const value = (globalThis as { __TAILFIN_TILE_SOURCE__?: unknown }).__TAILFIN_TILE_SOURCE__;
  return value === 'direct' || value === 'proxy' ? value : 'auto';
}

function origin(): string {
  return globalThis.location?.origin ?? '';
}

function readChoice(): boolean | undefined {
  const choice = readTileSourceChoice(origin());
  if (!choice || Date.now() - choice.ts > PROBE_TTL_MS) return undefined;
  return choice.relay;
}

function writeChoice(value: boolean): void {
  writeTileSourceChoice(origin(), { relay: value, ts: Date.now() });
}

async function reachable(url: string): Promise<boolean> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS);
  try {
    await fetch(url, {
      mode: 'no-cors',
      cache: 'no-store',
      credentials: 'omit',
      signal: controller.signal,
      redirect: 'follow',
    });
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

export async function bootstrapTileSource(): Promise<void> {
  mode = injectedMode();

  if (mode === 'direct') {
    setTileRelay(false);
    return;
  }

  if (mode === 'proxy') {
    setTileRelay(await reachable(relayTileUrl(PROBE_PROVIDER, PROBE_TILE)));
    return;
  }

  const cached = readChoice();
  if (cached !== undefined) {
    setTileRelay(cached);
    return;
  }

  const direct = await reachable(upstreamTileUrl(PROBE_PROVIDER, PROBE_TILE));
  const relay = direct ? false : await reachable(relayTileUrl(PROBE_PROVIDER, PROBE_TILE));
  setTileRelay(relay);
  writeChoice(relay);
}

export function tileSourceMode(): TileSourceMode {
  return mode;
}
