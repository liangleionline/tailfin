// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from 'vitest';

const DEM_PATH = 'terrarium/1/2/3.png';
const DEM_UPSTREAM = 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/1/2/3.png';
const DEM_RELAY = '/tiles/dem/terrarium/1/2/3.png';
const IMAGERY_PATH = 'tile/1/0/2?blankTile=false';
const IMAGERY_UPSTREAM =
  'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/1/0/2?blankTile=false';
const STORAGE_KEY = 'tailfin:tile-source:v1';

function ok() {
  return { ok: true, status: 200 };
}

function cachedChoice(relay: boolean, origin = globalThis.location.origin) {
  return JSON.stringify({ origin, relay, ts: Date.now() });
}

async function load(mode: string, impl: (url: string) => unknown) {
  vi.resetModules();
  (globalThis as { __TAILFIN_TILE_SOURCE__?: string }).__TAILFIN_TILE_SOURCE__ = mode;
  vi.stubGlobal(
    'fetch',
    vi.fn((input: string) => Promise.resolve(impl(input))),
  );
  const source = await import('@/platform/tiles/tile-source');
  const endpoint = await import('@/world/tiles/tile-endpoint');
  return { source, endpoint };
}

beforeEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
  globalThis.localStorage.clear();
});

it('keeps upstream urls when the mode is direct', async () => {
  const { source, endpoint } = await load('direct', () => ok());
  await source.bootstrapTileSource();
  expect(endpoint.tileRelayEnabled()).toBe(false);
  expect(endpoint.tileUrl('dem', DEM_PATH)).toBe(DEM_UPSTREAM);
  expect(endpoint.tileUrl('imagery', IMAGERY_PATH)).toBe(IMAGERY_UPSTREAM);
});

it('rewrites urls to the relay when proxy is reachable', async () => {
  const { source, endpoint } = await load('proxy', () => ok());
  await source.bootstrapTileSource();
  expect(endpoint.tileRelayEnabled()).toBe(true);
  expect(endpoint.tileUrl('dem', DEM_PATH)).toBe(DEM_RELAY);
  expect(endpoint.tileUrl('imagery', IMAGERY_PATH)).toBe('/tiles/imagery/' + IMAGERY_PATH);
});

it('falls back to upstream when the relay is missing', async () => {
  const { source, endpoint } = await load('proxy', () => {
    throw new Error('relay down');
  });
  await source.bootstrapTileSource();
  expect(endpoint.tileRelayEnabled()).toBe(false);
  expect(endpoint.tileUrl('dem', DEM_PATH)).toBe(DEM_UPSTREAM);
});

it('probes upstream first in auto mode and remembers the verdict', async () => {
  const { source, endpoint } = await load('auto', (url) => {
    if (url.startsWith('/tiles/')) return ok();
    throw new Error('blocked');
  });
  await source.bootstrapTileSource();
  expect(endpoint.tileRelayEnabled()).toBe(true);
  expect(globalThis.localStorage.getItem(STORAGE_KEY)).toContain('"relay":true');
});

it('reuses a cached direct verdict without probing again', async () => {
  const probe = vi.fn<() => Promise<{ ok: boolean; status: number }>>(() => Promise.resolve(ok()));
  vi.stubGlobal('fetch', probe);
  globalThis.localStorage.setItem(STORAGE_KEY, cachedChoice(false));
  (globalThis as { __TAILFIN_TILE_SOURCE__?: string }).__TAILFIN_TILE_SOURCE__ = 'auto';
  const source = await import('@/platform/tiles/tile-source');
  const endpoint = await import('@/world/tiles/tile-endpoint');
  await source.bootstrapTileSource();
  expect(endpoint.tileRelayEnabled()).toBe(false);
  expect(probe).not.toHaveBeenCalled();
});

it('ignores a cached verdict recorded on another origin', async () => {
  const { source, endpoint } = await load('auto', (url) => {
    if (url.startsWith('/tiles/')) return ok();
    throw new Error('blocked');
  });
  globalThis.localStorage.setItem(STORAGE_KEY, cachedChoice(false, 'https://elsewhere.test'));
  await source.bootstrapTileSource();
  expect(endpoint.tileRelayEnabled()).toBe(true);
});
