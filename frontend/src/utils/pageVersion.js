const BUILT_FILE = /\/assets\/[^"?]+/g;

/**
 * @param {string} served
 * @param {string[]} running
 */
export function isAnotherVersion(served, running) {
  const files = served.match(BUILT_FILE) ?? [];
  return files.some((file) => !running.some((url) => url.endsWith(file)));
}

/** @param {string[]} running */
export async function servesAnotherVersion(running) {
  try {
    const response = await fetch('/', { cache: 'no-store' });
    return isAnotherVersion(await response.text(), running);
  } catch {
    return false;
  }
}
