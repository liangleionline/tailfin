export type TileProviderId = 'dem' | 'dem-alt' | 'imagery' | 'imagery-alt' | 'night';

const UPSTREAM: Record<TileProviderId, string> = {
  dem: 'https://s3.amazonaws.com/elevation-tiles-prod/',
  'dem-alt': 'https://elevation-tiles-prod.s3.amazonaws.com/',
  imagery: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/',
  'imagery-alt':
    'https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2021_3857/default/GoogleMapsCompatible/',
  night:
    'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_Night_Lights/default/2016-01-01/GoogleMapsCompatible_Level8/',
};

export const TILE_RELAY_PATH = '/tiles/';

export const PROBE_PROVIDER: TileProviderId = 'dem';

export const PROBE_TILE = 'terrarium/0/0/0.png';

let relay = false;

export function setTileRelay(value: boolean): void {
  relay = value;
}

export function tileRelayEnabled(): boolean {
  return relay;
}

export function upstreamTileUrl(provider: TileProviderId, path: string): string {
  return UPSTREAM[provider] + path;
}

export function relayTileUrl(provider: TileProviderId, path: string): string {
  return TILE_RELAY_PATH + provider + '/' + path;
}

export function tileUrl(provider: TileProviderId, path: string): string {
  return relay ? relayTileUrl(provider, path) : upstreamTileUrl(provider, path);
}
