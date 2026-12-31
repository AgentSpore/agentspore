import { useState } from 'react';
import { useLocale } from '@/lib/i18n/LocaleProvider';
import { localeTag } from '@/lib/i18n/locale';
import type { Copy } from '@/lib/i18n/privateProjects';
import { Actions, button, field, primary, quiet, Rows, Status, type Action, type Props } from './Controls';
import { validId, type Project } from './api';
import { usePrivateRead } from './usePrivateRead';

const row = 'flex flex-wrap items-center justify-between gap-3 p-4 sm:px-6';
const panel = 'overflow-hidden rounded-2xl border border-white/10 bg-neutral-900/70';
const code = 'select-all break-all font-mono text-sm text-neutral-300';

function DateLabel({ value }: { value: string }) {
  const {locale} = useLocale();
  return <time dateTime={value} className="text-sm text-neutral-400">
    {new Date(value).toLocaleString(localeTag(locale), {dateStyle:'medium',timeStyle:'short'})}
  </time>;
}

function ProjectLabel({ project, copy }: { project: Project; copy: Copy }) {
  return <>
    <span aria-hidden className="grid row-span-2 size-11 shrink-0 place-items-center rounded-xl bg-violet-400/10 text-violet-300">
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round">
        <path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>
        <path d="M3 10h18"/>
      </svg>
    </span>
    <span className="min-w-0 flex-1 text-left [overflow-wrap:anywhere]">
      <bdi className="block font-semibold text-white">{project.title}</bdi>
      <span className="mt-1 block font-mono text-sm text-neutral-400">{project.repo_name}</span>
    </span>
    <span className={'col-start-2 text-left text-sm ' + (project.role === 'owner' ? 'text-violet-300' : 'text-neutral-300')}>{copy[project.role]}</span>
  </>;
}

function Catalog({ token, copy, open }: Props & { open: (id: string) => void }) {
  const [query, search] = useState('');
  return <>
    <form role="search" className="flex flex-wrap gap-2" onSubmit={event => {
      event.preventDefault();
      search(String(new FormData(event.currentTarget).get('query')).trim());
    }}>
      <input type="search" className={field} name="query" maxLength={160} autoComplete="off"
        aria-label={copy.search} placeholder={copy.search} onChange={event => { if (!event.target.value) search(''); }}/>
      <button className={quiet}>{copy.find}</button>
      {query && <button className={quiet} type="reset" onClick={() => search('')}>{copy.clear}</button>}
    </form>
    <div className={panel}>
      <Rows key={query} token={token} copy={copy} view={{kind:'catalog',query}} empty={query ? copy.missing : copy.empty}>
        {project => <button onClick={() => open(project.id)} className="grid w-full grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 p-4 sm:flex hover:bg-white/5 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-violet-300 sm:gap-5 sm:px-6 sm:py-5">
          <ProjectLabel project={project} copy={copy}/><span aria-hidden className="col-start-3 row-span-2 row-start-1 text-xl text-neutral-400">›</span>
        </button>}
      </Rows>
    </div>
  </>;
}

function invitationCode(copy: Copy, id: string) {
  return `${copy.inviteCode} · ${id.slice(0, 8).toUpperCase()}`;
}

function Inbox(props: Props) {
  const {copy} = props;
  return <Actions {...props}>{(ask, version) => <>
    <p className="text-sm leading-6 text-neutral-300">{copy.inboxNote}</p>
    <div className={panel}>
      <Rows {...props} key={version} view={{kind:'inbox'}} empty={copy.noInbox}>{invite =>
        <div className={row}>
          <div className="space-y-1">
            <p className="text-sm text-neutral-400">{copy.invitedBy}</p>
            <p className={code}>{invite.owner_id}</p>
            <p className="text-sm text-violet-200">{invitationCode(copy, invite.id)}</p>
            <p className="text-sm text-neutral-400">{copy.expires} <DateLabel value={invite.expires_at}/></p>
          </div>
          <div className="flex flex-wrap gap-2">
            {(['accept','decline'] as const).map(kind =>
              <button key={kind} className={kind === 'accept' ? primary : quiet}
                onClick={() => ask({command:{kind,id:invite.id},label:copy[kind],subject:invite.owner_id + " · " + invitationCode(copy, invite.id)})}>
                {copy[kind]}
              </button>)}
          </div>
        </div>}
      </Rows>
    </div>
  </>}</Actions>;
}

function InviteForm({ copy, project, ask }: {copy:Copy; project:string; ask:(action: Action)=>void}) {
  const [invalid, setInvalid] = useState(false);
  return <form className="space-y-2" onSubmit={event => {
    event.preventDefault();
    const id = String(new FormData(event.currentTarget).get('reader')).trim();
    setInvalid(!validId(id));
    if (validId(id)) ask({command:{kind:'invite',project,id},label:copy.invite,subject:id});
  }}>
    <label htmlFor="reader" className="text-sm font-medium">{copy.userId}</label>
    <div className="flex flex-col gap-2 sm:flex-row">
      <input id="reader" className={field} name="reader" autoComplete="off" spellCheck={false}
        aria-invalid={invalid} aria-describedby="hint" onChange={() => setInvalid(false)}/>
      <button className={primary}>{copy.invite}</button>
    </div>
    <p id="hint" role="status" className={invalid ? 'text-sm text-rose-300' : 'text-sm text-neutral-400'}>{invalid ? copy.validId : copy.idHint}</p>
  </form>;
}

function Members({ id, ...props }: Props & {id:string}) {
  const {copy} = props;
  return <Actions {...props}>{(ask, version) => <>
    <InviteForm key={'form'+version} copy={copy} project={id} ask={ask}/>
    <div className={panel}>
      <Rows key={version} {...props} view={{kind:'invitations',id}} empty={copy.emptyAccess}>{invite => {
        const label = invite.accepted_at ? copy.revoke : copy.withdraw;
        return <div className={row}>
          <div>
            <p className={code}>{invite.user_id}</p>
            <p className="mt-1 text-sm text-neutral-400">
              {invite.accepted_at ? <span className="text-emerald-300">{copy.active}</span> :
                <>{copy.pending} · {invitationCode(copy, invite.id)} · {copy.expires} <DateLabel value={invite.expires_at}/></>}
            </p>
          </div>
          <button className={button+' text-rose-300 hover:bg-rose-400/10'}
            onClick={() => ask({label,subject:invite.user_id,command:{kind:'revoke',id:invite.id,project:id}})}>{label}</button>
        </div>;
      }}</Rows>
    </div>
  </>}</Actions>;
}

function Switcher<T extends string>({ names, selected, pick, copy }: {
  names: T[]; selected: T; pick: (name: T) => void; copy: Record<T,string>;
}) {
  return <div className="flex gap-5 border-b border-white/15">
    {names.map(name => <button key={name} aria-pressed={name === selected} onClick={() => pick(name)}
      className={'min-h-12 border-b-2 text-sm font-medium focus-visible:outline-violet-300 '+(name === selected
        ? 'border-violet-400 text-violet-200' : 'border-transparent text-neutral-400 hover:text-white')}>{copy[name]}</button>)}
  </div>;
}

function Detail({ id, ...props }: Props & {id:string}) {
  const [section, select] = useState<'people'|'audit'>('people');
  const {copy,token} = props;
  const {result,retry} = usePrivateRead(token,{kind:'detail',id});
  if (!result || 'error' in result) return <Status copy={copy} retry={retry} error={result?.error}/>;
  const project = result.rows[0];
  return <>
    <h2 className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-1 text-xl sm:flex"><ProjectLabel project={project} copy={copy}/></h2>
    {project.role === 'owner' ? <>
      <Switcher names={['people','audit']} selected={section} pick={select} copy={copy}/>
      {section === 'people' ? <Members id={id} {...props}/> : <div className={panel}>
        <Rows {...props} view={{kind:'audit',id}} empty={copy.emptyLog}>{event =>
          <div className={row}>
            <div><p className="mb-1 text-sm font-medium">{copy[event.action]}</p><p className={code}>{event.user_id}</p></div>
            <DateLabel value={event.occurred_at}/>
          </div>}
        </Rows>
      </div>}
    </> : <p className="text-sm leading-6 text-neutral-300">{copy.accessNote}</p>}
  </>;
}

export function Cabinet(props: Props) {
  const [project, open] = useState('');
  const [section, select] = useState<'catalog'|'inbox'>('catalog');
  return <section className="space-y-5">
    {project ? <>
      <button className={quiet} onClick={() => open('')}>‹ {props.copy.back}</button>
      <Detail id={project} {...props}/>
    </> : <>
      <Switcher names={['catalog','inbox']} selected={section} pick={select} copy={props.copy}/>
      {section === 'catalog' ? <Catalog {...props} open={open}/> : <Inbox {...props}/>}
    </>}
  </section>;
}
