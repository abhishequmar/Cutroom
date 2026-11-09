/** Waveform peaks from `peaks.json` (0–255 per 1/50 s), fetched once per file and shrunk to a few bars. */

interface PeaksFile {
  perSecond: number;
  peaks: number[];
}

const cache = new Map<string, Promise<PeaksFile>>();
const EMPTY: PeaksFile = { perSecond: 50, peaks: [] };

function load(url: string): Promise<PeaksFile> {
  let p = cache.get(url);
  if (!p) {
    p = fetch(url, { credentials: "same-origin" })
      .then((r) => (r.ok ? (r.json() as Promise<PeaksFile>) : EMPTY))
      .catch(() => EMPTY);
    cache.set(url, p);
  }
  return p;
}

/**
 * `count` bars from 0 to 1: the loudest peak in each slice, scaled to the loudest in the
 * whole file (so a trimmed part keeps its level). `from`/`to` pick seconds of the file.
 */
export async function bars(url: string, count: number, from = 0, to?: number): Promise<number[]> {
  const f = await load(url);
  const peaks = f.peaks;
  if (peaks.length === 0 || count < 1) return [];
  const rate = f.perSecond || 50;
  const a = Math.max(0, Math.floor(from * rate));
  const b = Math.min(peaks.length, to === undefined ? peaks.length : Math.ceil(to * rate));
  if (b <= a) return [];
  let top = 1;
  for (const v of peaks) top = Math.max(top, v);
  const out: number[] = [];
  const step = (b - a) / count;
  for (let i = 0; i < count; i++) {
    let m = 0;
    const end = Math.min(b, a + Math.ceil((i + 1) * step));
    for (let j = a + Math.floor(i * step); j < end; j++) m = Math.max(m, peaks[j]);
    out.push(m / top);
  }
  return out;
}
