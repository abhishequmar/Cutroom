/** Waveform peaks from `peaks.json` (0–255 per 1/50 s), fetched once per file and shrunk to a few bars. */

interface PeaksFile {
  perSecond: number;
  peaks: number[];
}

const cache = new Map<string, Promise<number[]>>();

function load(url: string): Promise<number[]> {
  let p = cache.get(url);
  if (!p) {
    p = fetch(url, { credentials: "same-origin" })
      .then((r) => (r.ok ? (r.json() as Promise<PeaksFile>) : { perSecond: 50, peaks: [] }))
      .then((f) => f.peaks)
      .catch(() => []);
    cache.set(url, p);
  }
  return p;
}

/** `count` bars from 0 to 1: the loudest peak in each slice, scaled to the loudest overall. */
export async function bars(url: string, count: number): Promise<number[]> {
  const peaks = await load(url);
  if (peaks.length === 0) return [];
  const out: number[] = [];
  const step = peaks.length / count;
  let top = 1;
  for (let i = 0; i < count; i++) {
    let m = 0;
    const end = Math.min(peaks.length, Math.ceil((i + 1) * step));
    for (let j = Math.floor(i * step); j < end; j++) m = Math.max(m, peaks[j]);
    out.push(m);
    top = Math.max(top, m);
  }
  return out.map((v) => v / top);
}
