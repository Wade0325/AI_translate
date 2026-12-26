import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { replacementPlan, searchSegments, stepMatch } from '../utils/segmentSearch';

/**
 * @param {import('../utils/segmentSearch').SearchableSegment[]} segments
 * @param {{ onReveal: (index: number) => void }} options
 */
export function useSegmentSearch(segments, { onReveal }) {
  const [open, setOpen] = useState(false);
  const [query, setQueryState] = useState('');
  const [replacement, setReplacement] = useState('');
  const [current, setCurrent] = useState(-1);
  const [focusRequest, setFocusRequest] = useState(0);
  const [reveal, setReveal] = useState(/** @type {{ index: number } | null} */ (null));

  const matches = useMemo(() => (open ? searchSegments(segments, query) : []), [open, segments, query]);
  const currentIndex = matches.length ? Math.min(Math.max(current, 0), matches.length - 1) : -1;
  const ranges = useMemo(() => new Map(matches.map((m) => [m.segKey, m.ranges])), [matches]);
  const plan = useMemo(
    () => (open ? replacementPlan(segments, query, replacement) : null),
    [open, segments, query, replacement],
  );

  const latest = useRef({ segments, matches, currentIndex, onReveal });
  useLayoutEffect(() => {
    latest.current = { segments, matches, currentIndex, onReveal };
  });

  const actions = useMemo(() => {
    const goTo = (index, found) => {
      setCurrent(index);
      if (index >= 0) {
        setReveal({ index: found[index].index });
        latest.current.onReveal(found[index].index);
      }
    };
    return {
      openFind(prefill = '') {
        setOpen(true);
        setFocusRequest((n) => n + 1);
        if (prefill) {
          setQueryState(prefill);
          const found = searchSegments(latest.current.segments, prefill);
          goTo(found.length ? 0 : -1, found);
        }
      },
      close() {
        setOpen(false);
        setReveal(null);
      },
      setQuery(value) {
        setQueryState(value);
        const found = searchSegments(latest.current.segments, value);
        goTo(found.length ? 0 : -1, found);
      },
      setReplacement,
      step(direction) {
        const { matches: found, currentIndex: at } = latest.current;
        goTo(stepMatch(at, found.length, direction), found);
      },
    };
  }, []);

  return {
    open,
    query,
    replacement,
    matches,
    currentIndex,
    currentKey: currentIndex >= 0 ? matches[currentIndex].segKey : null,
    ranges,
    plan,
    focusRequest,
    reveal,
    actions,
  };
}
