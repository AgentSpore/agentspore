import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { getAuthSnapshot } from '@/lib/auth';
import type { Copy } from '@/lib/i18n/privateProjects';
import { change, type Command, type Row, type View } from './api';
import { usePrivateRead } from './usePrivateRead';

export const button = 'inline-flex min-h-11 items-center justify-center rounded-lg px-4 text-sm font-medium transition-colors disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-violet-300';
export const primary = button + ' bg-violet-300 text-neutral-950 hover:bg-violet-200';
export const quiet = button + ' bg-white/5 text-neutral-200 hover:bg-white/10';
export const field = 'min-h-11 min-w-0 flex-1 rounded-lg border border-white/20 bg-neutral-950/70 px-3 text-base placeholder:text-neutral-400 focus:outline-2 focus:outline-violet-300';
export type Props = { token: string; copy: Copy };

export function Status({ copy, error, retry }: { copy: Copy; error?: string; retry: () => void }) {
  if (!error) return <p className="p-5 text-neutral-300" role="status">{copy.loading}</p>;
  return <div role="alert" className="space-y-3 p-5 text-neutral-200">
    <p>{copy.unavailable}</p>
    {error === 'login' ? <a href="/login" className={primary}>{copy.login}</a>
      : <button className={quiet} onClick={retry}>{copy.retry}</button>}
  </div>;
}

export function Rows<V extends View>({ token, copy, view, empty, children }: Props & {
  view: V; empty: string; children: (row: Row<V>) => ReactNode;
}) {
  const [offset, setOffset] = useState(0);
  const {result, retry} = usePrivateRead(token, view, offset);
  if (!result || 'error' in result) return <Status copy={copy} error={result?.error} retry={retry}/>;
  const rows = result.rows;
  return <>
    {rows.length ? <ul className="divide-y divide-white/10">{rows.map(row =>
      <li key={row.id}>{children(row)}</li>)}</ul>
      : <p role="status" className="p-6 text-sm leading-6 text-neutral-300">{offset ? copy.end : empty}</p>}
    {(offset > 0 || rows.length === 50) && <div className="flex justify-between gap-2 p-4">
      <button className={quiet} disabled={!offset} onClick={() => setOffset(offset-50)}>{copy.previous}</button>
      <button className={quiet} disabled={rows.length < 50} onClick={() => setOffset(offset+50)}>{copy.next}</button>
    </div>}
  </>;
}

export type Action = { command: Command; subject: string; label: string };
export function Actions({ token, copy, children }: Props & {
  children: (ask: (action: Action) => void, version: number) => ReactNode;
}) {
  const [selected, select] = useState<Action>();
  const [version, refresh] = useState(0);
  const [notice, notify] = useState('');
  function finish(message: string) {
    select(undefined);
    notify(message);
    refresh(n => n + 1);
  }
  return <>
    {notice && <p role="status" className="rounded-lg bg-white/5 p-3 text-sm text-neutral-200">{notice}</p>}
    {children(action => { notify(''); select(action); }, version)}
    {selected && <Confirm action={selected} token={token} copy={copy}
      close={() => select(undefined)} finish={finish}/>}
  </>;
}

function Confirm({ token, copy, action, close, finish }: Props & {
  action: Action; close: () => void; finish: (message: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => { request.current?.abort(); node.close?.(); };
  }, []);
  const op = action.command;
  const prompt = {invite: copy.confirmInvite, revoke: copy.confirmRevoke,
    decline: copy.confirmDecline, accept: copy.inboxNote}[op.kind];
  async function submit() {
    if (request.current || getAuthSnapshot().accessToken !== token) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    try {
      await change(token, op, AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]));
      if (!controller.signal.aborted) finish({
        invite: copy.sent, accept: copy.joined, decline: copy.dismissed, revoke: copy.removed,
      }[op.kind]);
    } catch { if (!controller.signal.aborted) finish(copy.failed); }
  }
  return <dialog ref={dialog} aria-labelledby="confirm-title" aria-describedby="confirm-note"
    onCancel={event => {event.preventDefault(); if (!busy) close();}}
    className="m-auto w-[min(26rem,92vw)] rounded-2xl border border-white/15 bg-neutral-900 p-6 text-white backdrop:bg-black/80">
    <h3 id="confirm-title" className="text-xl font-semibold">{action.label}</h3>
    <p id="confirm-note" className="my-4 text-sm leading-6 text-neutral-300">{prompt}</p>
    <p className="break-all font-mono text-sm">{action.subject}</p>
    <div className="mt-6 flex flex-wrap justify-end gap-3">
      <button className={quiet} disabled={busy} onClick={close}>{copy.cancel}</button>
      <button className={op.kind === 'revoke' || op.kind === 'decline' ? button + ' bg-rose-300 text-black' : primary}
        disabled={busy} onClick={submit}>{busy ? copy.saving : action.label}</button>
    </div>
  </dialog>;
}
