const FORMATS = [
  { key: 'lrc', name: 'LRC', label: 'LRC (Lyrics)', desc: 'Lyrics format' },
  { key: 'srt', name: 'SRT', label: 'SRT (Subtitles)', desc: 'SubRip format with timestamps' },
  { key: 'vtt', name: 'VTT', label: 'VTT (WebVTT)', desc: 'Web Video Text Tracks' },
  { key: 'txt', name: 'TXT', label: 'TXT (Plain Text)', desc: 'Plain text without timestamps' },
];

export const downloadFormats = FORMATS.map(({ key, name }) => ({ key, label: name }));

export const downloadFormatsLong = FORMATS.map(({ key, name }) => ({ key, label: `${name} 格式` }));

export const downloadFormatsDetailed = FORMATS;
