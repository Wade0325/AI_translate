const RETRY_MAX_MS = 30_000;

const retryDelayMs = (failures) => Math.min(1000 * 2 ** (failures - 1), RETRY_MAX_MS);

export function createProviderListStore({ load, schedule = setTimeout, cancel = clearTimeout }) {
  let state = { providerList: null, failed: false };
  let failures = 0;
  let loading = null;
  let retryTimer = null;
  const listeners = new Set();

  const update = (next) => {
    state = next;
    listeners.forEach((listener) => listener());
  };

  function reload() {
    if (retryTimer !== null) {
      cancel(retryTimer);
      retryTimer = null;
    }
    if (!loading) {
      loading = load()
        .then(
          (providerList) => {
            failures = 0;
            update({ providerList, failed: false });
          },
          (error) => {
            console.error('讀取供應商清單失敗:', error);
            failures += 1;
            update({ providerList: state.providerList, failed: true });
            retryTimer = schedule(() => {
              retryTimer = null;
              reload();
            }, retryDelayMs(failures));
          },
        )
        .finally(() => {
          loading = null;
        });
    }
    return loading;
  }

  return {
    getSnapshot: () => state,
    subscribe(listener) {
      listeners.add(listener);
      if (!state.providerList && !loading && retryTimer === null) reload();
      return () => listeners.delete(listener);
    },
    reload,
  };
}
