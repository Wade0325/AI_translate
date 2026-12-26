import { describe, expect, it } from 'vitest';
import { createWeightsDownloadStore } from './weightsDownloadStore.js';

/** 後端的狀態（GET /setting/local-models/status），只留下載進度用到的欄位。 */
const status = (state, downloaded = null) => ({
  standalone: true,
  all_downloaded: state === 'completed',
  download: { state, downloaded_bytes: downloaded, total_bytes: 3_680_402_102 },
});

/**
 * 假的後端：machine.status 是現在的狀態，按下載之後照 onStart 變。
 *
 * @param {any} initial
 * @param {{ onStart?: (machine: any) => void }} [options]
 */
function fakeMachine(initial, { onStart = () => {} } = {}) {
  const machine = { status: initial, asked: 0, started: 0 };
  machine.load = async () => {
    machine.asked += 1;
    return machine.status;
  };
  machine.start = async () => {
    machine.started += 1;
    await onStart(machine);
  };
  return machine;
}

// 下載中多久再問一次：不真的等，由測試決定什麼時候到時間
function manualTimers() {
  const pending = new Map();
  let nextId = 1;
  return {
    pending,
    schedule: (fn) => {
      const id = nextId;
      nextId += 1;
      pending.set(id, fn);
      return id;
    },
    cancel: (id) => pending.delete(id),
    async fire() {
      const due = [...pending.values()];
      pending.clear();
      due.forEach((fn) => fn());
      await settle();
    },
  };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

function storeWith(machine, timers = manualTimers()) {
  return createWeightsDownloadStore({
    load: () => machine.load(), start: () => machine.start(), schedule: timers.schedule, cancel: timers.cancel,
  });
}

/** 一處用到下載進度的畫面：shown 是它現在看到的；leave 是離開那一頁。 */
function watch(store) {
  const view = { shown: store.getSnapshot(), leave: null };
  view.leave = store.subscribe(() => { view.shown = store.getSnapshot(); });
  return view;
}

describe('模型權重的下載：整個 app 是同一個', () => {
  it('按下載之後進度自己更新，下載完就不再問', async () => {
    const timers = manualTimers();
    const machine = fakeMachine(status('idle'), { onStart: (m) => { m.status = status('downloading', 0); } });
    const store = storeWith(machine, timers);
    const page = watch(store);
    await settle();
    expect(page.shown.status.download.state).toBe('idle');

    await store.download();
    expect(page.shown.status.download.downloaded_bytes).toBe(0);

    machine.status = status('downloading', 1_400_000_000);
    await timers.fire();
    expect(page.shown.status.download.downloaded_bytes).toBe(1_400_000_000);

    machine.status = status('completed');
    await timers.fire();
    expect(page.shown.status.all_downloaded).toBe(true);
    expect(timers.pending.size).toBe(0);
  });

  it('兩頁看到同樣的進度，下載中也只有一邊在問', async () => {
    const timers = manualTimers();
    const machine = fakeMachine(status('downloading', 0));
    const store = storeWith(machine, timers);
    const [settings, transcribe] = [watch(store), watch(store)];
    await settle();

    machine.status = status('downloading', 1_400_000_000);
    const asked = machine.asked;
    await timers.fire();

    expect(machine.asked).toBe(asked + 1);
    expect(settings.shown.status.download.downloaded_bytes).toBe(1_400_000_000);
    expect(transcribe.shown).toBe(settings.shown);

    // 其中一頁關掉，另一頁照樣自己更新
    settings.leave();
    expect(store.getSnapshot()).toBe(transcribe.shown);
    machine.status = status('completed');
    await timers.fire();
    expect(transcribe.shown.status.all_downloaded).toBe(true);
  });

  it('沒有人在看就停下；再打開時從頭問，不先給舊的', async () => {
    const timers = manualTimers();
    const machine = fakeMachine(status('downloading', 0));
    const store = storeWith(machine, timers);
    const page = watch(store);
    await settle();

    page.leave();
    expect(timers.pending.size).toBe(0);

    machine.status = status('completed');
    const again = watch(store);
    expect(again.shown.status).toBeNull();
    await settle();
    expect(again.shown.status.all_downloaded).toBe(true);
  });

  it('不能開始下載時留下原因，再按一次就清掉；開始之前按鈕都在等', async () => {
    const machine = fakeMachine(status('idle'), {
      onStart: () => { throw new Error('磁碟空間不足：需要約 6 GB，目前剩餘 1.2 GB'); },
    });
    const store = storeWith(machine);
    const [settings, transcribe] = [watch(store), watch(store)];
    await settle();
    expect(settings.shown).toMatchObject({ starting: false, startError: null });

    const refused = store.download();
    expect(transcribe.shown.starting).toBe(true);
    await refused;
    expect(settings.shown).toMatchObject({ starting: false, startError: '磁碟空間不足：需要約 6 GB，目前剩餘 1.2 GB' });

    machine.start = async () => { machine.status = status('downloading', 0); };
    const again = store.download();
    expect(settings.shown.startError).toBeNull();
    await again;
    expect(settings.shown).toMatchObject({ starting: false, startError: null });
    expect(settings.shown.status.download.state).toBe('downloading');
  });

  it('一時問不到時留著上次的進度，下載中照樣再問', async () => {
    const timers = manualTimers();
    const machine = fakeMachine(status('downloading', 1_000_000_000));
    const store = storeWith(machine, timers);
    const page = watch(store);
    await settle();

    const answer = machine.load;
    machine.load = async () => { throw new Error('連不上'); };
    await timers.fire();
    expect(page.shown.status.download.downloaded_bytes).toBe(1_000_000_000);

    machine.load = answer;
    machine.status = status('completed');
    await timers.fire();
    expect(page.shown.status.all_downloaded).toBe(true);
  });

  it('第一次就問不到時沒有狀態，也不一直問', async () => {
    const timers = manualTimers();
    const machine = fakeMachine(null);
    machine.load = async () => { throw new Error('連不上'); };
    const store = storeWith(machine, timers);
    const page = watch(store);
    await settle();

    expect(page.shown.status).toBeNull();
    expect(timers.pending.size).toBe(0);
  });

  it('先問的比較慢回來時，不蓋掉後問的', async () => {
    const machine = fakeMachine(null);
    const answers = [];
    machine.load = () => new Promise((resolve) => { answers.push(resolve); });
    const store = storeWith(machine);
    const page = watch(store);
    // 按下載：開始之後另外問一次。打開頁面時問的那一次還沒回來，回來時說的是下載之前的事
    const downloading = store.download();
    await settle();
    expect(answers).toHaveLength(2);

    answers[1](status('downloading', 0));
    await downloading;
    answers[0](status('idle'));
    await settle();

    expect(page.shown.status.download.state).toBe('downloading');
  });
});
