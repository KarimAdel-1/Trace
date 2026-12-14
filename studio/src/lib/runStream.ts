/* Live run subscription: feeds the SSE event stream of one run into a RunModel and re-renders at
 * most once per animation frame, so high event rates stay smooth. A run that already finished is
 * loaded from the store in one request instead of being replayed through the stream. When the
 * server signals the end of a live stream, the stored run is fetched, again if its verdict is still
 * being worked out (the kernel trace of a run can take a while to arrive). */
import { useEffect, useRef, useState } from 'react';
import { errorMessage, getApi, type TraceApi } from '../api';
import { isRunActive, type RunDetail } from '../types';
import { RunModel } from './runModel';

export interface RunStreamState {
  model: RunModel;
  version: number;
  /** the run's state is not known yet (first request in flight) */
  loading: boolean;
  /** events are still arriving */
  live: boolean;
  /** final stored run, available once the stream ended */
  detail: RunDetail | null;
  /** non-fatal connection notice (the browser retries by itself) */
  notice: string | null;
  /** fatal problem: the run could not be streamed */
  error: string | null;
}

export function useRunStream(runId: string | undefined): RunStreamState {
  const modelRef = useRef<RunModel>(new RunModel());
  const [version, setVersion] = useState(0);
  const [live, setLive] = useState(false);
  const [loading, setLoading] = useState(false);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    modelRef.current = new RunModel();
    setVersion((v) => v + 1);
    setDetail(null);
    setNotice(null);
    setError(null);
    if (!runId) {
      setLive(false);
      setLoading(false);
      return;
    }
    setLive(false);
    setLoading(true);
    let alive = true;
    let frame = 0;
    let retry = 0;
    let close: (() => void) | null = null;
    const model = modelRef.current;

    const schedule = () => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        if (alive) setVersion(model.version);
      });
    };

    const loadFinal = async () => {
      try {
        const api = await getApi();
        const d = await api.run(runId);
        if (!alive) return;
        // fill any events the stream missed (e.g. after a reconnect gap)
        for (const ev of d.events) model.add(ev);
        setDetail(d);
        setVersion(model.version);
        if (d.active) retry = window.setTimeout(() => void loadFinal(), 1000);
      } catch (e) {
        if (alive) setError(errorMessage(e));
      }
    };

    const startStream = (api: TraceApi) => {
      setLive(true);
      close = api.streamRun(runId, {
        onEvent: (ev) => {
          if (model.add(ev)) schedule();
          setNotice(null);
        },
        onEnd: () => {
          if (!alive) return;
          setLive(false);
          void loadFinal();
        },
        onError: (message, fatal) => {
          if (!alive) return;
          if (fatal) {
            setLive(false);
            // The stream may close because the run is unknown or already finished; the stored
            // run tells which.
            void loadFinal().then(() => alive && model.events.length === 0 && setError(message));
          } else {
            setNotice(message);
          }
        },
      });
    };

    // Ask the store first: a finished run needs no stream, an active one is streamed from seq 1.
    void (async () => {
      try {
        const api = await getApi();
        const d = await api.run(runId);
        if (!alive) return;
        setLoading(false);
        if (d.active || isRunActive(d.run)) {
          startStream(api);
        } else {
          for (const ev of d.events) model.add(ev);
          setDetail(d);
          setVersion(model.version);
        }
      } catch (e) {
        if (!alive) return;
        setLoading(false);
        // A just-created run may not be in the store yet; the stream waits for it.
        try {
          startStream(await getApi());
        } catch {
          setError(errorMessage(e));
        }
      }
    })();

    return () => {
      alive = false;
      if (frame) cancelAnimationFrame(frame);
      window.clearTimeout(retry);
      close?.();
    };
  }, [runId]);

  return { model: modelRef.current, version, loading, live, detail, notice, error };
}
