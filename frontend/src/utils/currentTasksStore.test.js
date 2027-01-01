import { describe, expect, it } from 'vitest';
import { createCurrentTasksStore } from './currentTasksStore';

const answer = (fields = {}) => ({ processing: [], queued: [], failed: [], batches: [], unseen_completed: 0, ...fields });
const BUSY = answer({ processing: [{ task_uuid: 'a' }] });
const DONE = answer({ unseen_completed: 1 });

const settle = () => new Promise((resolve) => { setTimeout(resolve); });

/** 伺服器的回答由測試決定什麼時候給；時間由測試撥，一次只會排著一件事 */
function setUp() {
  const asks = [];
  const timers = new Map();
  const visibility = { isHidden: false, listener: null };
  const store = createCurrentTasksStore({
    load: (signal) => new Promise((resolve, reject) => { asks.push({ resolve, reject, signal }); }),
    visibility: {
      hidden: () => visibility.isHidden,
      onChange(listener) {
        visibility.listener = listener;
        return () => { visibility.listener = null; };
      },
    },
    schedule: (run) => {
      const id = Symbol('timer');
      timers.set(id, run);
      return id;
    },
    cancel: (id) => timers.delete(id),
  });
  const stop = store.subscribe(() => {});
  return {
    store,
    asks,
    stop,
    waiting: () => timers.size,
    async answer(index, tasks) {
      asks[index].resolve(tasks);
      await settle();
    },
    async fail(index) {
      asks[index].reject(new TypeError('Failed to fetch'));
      await settle();
    },
    async timePasses() {
      const due = [...timers.values()];
      timers.clear();
      due.forEach((run) => run());
      await settle();
    },
    show(shown) {
      visibility.isHidden = !shown;
      visibility.listener();
    },
  };
}

describe('現在的狀況：一直問伺服器（#422 決定 28、30）', () => {
  it('一打開就問；等這一次回來，才排下一次', async () => {
    const { store, asks, answer: reply, timePasses } = setUp();
    expect(asks).toHaveLength(1);
    expect(store.getSnapshot()).toEqual({ tasks: null, unreachable: false });

    await reply(0, BUSY);
    expect(store.getSnapshot()).toEqual({ tasks: BUSY, unreachable: false });
    expect(asks).toHaveLength(1);

    await timePasses();
    expect(asks).toHaveLength(2);
  });

  it('問不到時原本的清單留著；照樣再問，問到了就恢復', async () => {
    const { store, asks, answer: reply, fail, timePasses } = setUp();
    await reply(0, BUSY);
    await timePasses();

    await fail(1);
    expect(store.getSnapshot()).toEqual({ tasks: BUSY, unreachable: true });

    await timePasses();
    await reply(2, DONE);
    expect(asks).toHaveLength(3);
    expect(store.getSnapshot()).toEqual({ tasks: DONE, unreachable: false });
  });

  it('一直沒有回來就放棄這一次，算問不到', async () => {
    const { store, asks, answer: reply, fail, timePasses } = setUp();
    await reply(0, BUSY);
    await timePasses();

    await timePasses();
    expect(asks[1].signal.aborted).toBe(true);
    await fail(1);

    expect(store.getSnapshot()).toEqual({ tasks: BUSY, unreachable: true });
  });

  it('要馬上問時，還沒回來的那一個作廢：它晚到了也不蓋掉新的', async () => {
    const { store, asks, answer: reply } = setUp();

    store.ask();
    expect(asks).toHaveLength(2);
    expect(asks[0].signal.aborted).toBe(true);
    await reply(1, DONE);
    await reply(0, BUSY);

    expect(store.getSnapshot()).toEqual({ tasks: DONE, unreachable: false });
  });

  it('看不到畫面時，還有沒結束的檔案就繼續問；都結束了就不問，切回來馬上問', async () => {
    const { asks, answer: reply, timePasses, waiting, show } = setUp();
    await reply(0, BUSY);
    show(false);
    await timePasses();
    expect(asks).toHaveLength(2);

    await reply(1, DONE);
    expect(waiting()).toBe(0);

    show(true);
    expect(asks).toHaveLength(3);
  });

  it('看不到畫面時，還在跑的批次算還沒結束，裡面的檔案都記成失敗了也一樣；停住的批次不算', async () => {
    const withBatch = (is_alive) => answer({ batches: [{ batch_id: 'b', is_alive, files: [{ status_code: 'FAILED' }] }] });
    const { asks, answer: reply, timePasses, waiting, show } = setUp();
    await reply(0, withBatch(true));
    show(false);
    await timePasses();
    expect(asks).toHaveLength(2);

    await reply(1, withBatch(null));
    await timePasses();
    expect(asks).toHaveLength(3);

    await reply(2, withBatch(false));
    expect(waiting()).toBe(0);
  });

  it('看不到畫面時，這個瀏覽器還在上傳也算還沒結束', async () => {
    const { store, asks, answer: reply, timePasses, show } = setUp();
    await reply(0, DONE);
    show(false);

    store.setSending(true);
    await timePasses();

    expect(asks).toHaveLength(2);
  });

  it('沒有人在看就停：不再問，還沒回來的作廢', async () => {
    const { asks, answer: reply, stop, timePasses, waiting } = setUp();
    await reply(0, BUSY);
    await timePasses();

    stop();

    expect(asks[1].signal.aborted).toBe(true);
    await timePasses();
    expect(waiting()).toBe(0);
    expect(asks).toHaveLength(2);
  });
});
