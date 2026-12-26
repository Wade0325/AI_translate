import { downloadFormats } from '../constants/downloadFormats';
import { renameExtension } from './download';

/**
 * @typedef {'corrected' | 'original'} TranscriptVersion
 * @typedef {{ key: string, label: string, type?: 'group', children?: MenuItem[] }} MenuItem
 */

/** @type {TranscriptVersion} */
export const CORRECTED = 'corrected';
/** @type {TranscriptVersion} */
export const ORIGINAL = 'original';

const VERSION_LABELS = { [CORRECTED]: '校正後版本', [ORIGINAL]: '原始轉錄' };

/**
 * @param {string} audioName
 * @param {string} format
 * @param {TranscriptVersion} version
 */
export function transcriptFileName(audioName, format, version) {
  return renameExtension(audioName, version === ORIGINAL ? `original.${format}` : format);
}

/**
 * @param {TranscriptVersion} version
 * @returns {MenuItem[]}
 */
const formatItems = (version) => downloadFormats.map((f) => ({ key: `${version}:${f.key}`, label: f.label }));

/**
 * @param {boolean} hasCorrections
 * @returns {MenuItem[]}
 */
export function downloadMenuItems(hasCorrections) {
  if (!hasCorrections) return formatItems(CORRECTED);
  return [CORRECTED, ORIGINAL].map((version) => ({
    key: version,
    type: 'group',
    label: VERSION_LABELS[version],
    children: formatItems(version),
  }));
}

/**
 * @param {string} key
 * @returns {{ version: TranscriptVersion, format: string }}
 */
export function downloadTarget(key) {
  const [version, format] = key.split(':');
  return { version: /** @type {TranscriptVersion} */ (version), format };
}
