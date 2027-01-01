import { useEffect } from 'react';
import { pageTitle } from '../utils/pageTitle';

const ORIGINAL = document.title;

/**
 * @param {import('../utils/tabNumbers').TabNumbers} numbers
 * @param {boolean} unreachable
 */
export function usePageTitle(numbers, unreachable) {
  const title = pageTitle(numbers, unreachable, ORIGINAL);
  useEffect(() => {
    document.title = title;
  }, [title]);
}
