// Where you were reading, per scope, for as long as the app runs. Kept in memory only: no words, terms or ids are
// written to the browser's storage, and a reload starts from the newest page again.
export type Place = {
  talkId: string;
  lineId: number | null;
  term: string;
  picked: { talkId: string; lineId: number } | null;
};

const places = new Map<string, Place>();

export function placeOf(scopeKey: string): Place | null {
  return places.get(scopeKey) ?? null;
}

export function keepPlace(scopeKey: string, place: Place): void {
  places.set(scopeKey, place);
}

/** Tests start from nothing. */
export function forgetPlaces(): void {
  places.clear();
}
