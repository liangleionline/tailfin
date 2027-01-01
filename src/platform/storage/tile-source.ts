import type { TileSourceChoice } from '@/platform/tiles/tile-source';
import { storageCatalog } from './catalog';
import { jsonSlot } from './json-slot';

interface StoredChoice extends TileSourceChoice {
  origin: string;
}

function decode(raw: unknown): StoredChoice | null {
  if (typeof raw !== 'object' || raw === null) return null;
  const { origin, relay, ts } = raw as { origin?: unknown; relay?: unknown; ts?: unknown };
  if (typeof origin !== 'string' || typeof relay !== 'boolean' || typeof ts !== 'number')
    return null;
  return { origin, relay, ts };
}

export function readTileSourceChoice(origin: string): TileSourceChoice | null {
  const stored = jsonSlot(storageCatalog.settings.tileSource, decode).read();
  if (!stored || stored.origin !== origin) return null;
  return { relay: stored.relay, ts: stored.ts };
}

export function writeTileSourceChoice(origin: string, choice: TileSourceChoice): void {
  const slot = jsonSlot(storageCatalog.settings.tileSource, decode);
  slot.write({ origin, relay: choice.relay, ts: choice.ts });
}
