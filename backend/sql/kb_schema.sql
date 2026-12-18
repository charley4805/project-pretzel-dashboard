-- Pretzel knowledge base (RAG), managed from the dashboard's Knowledge page.
--
-- Lives in its own `kb` schema inside the Pretzel.io database. Nothing in the
-- app schema references it, and Pretzel's Alembic env does not include other
-- schemas, so migrations there never touch it.
--
-- Access: the dashboard backend only (server-side DATABASE_URL). RLS is on with
-- no policies and the Supabase API roles get no grants, so PostgREST, the anon
-- key and logged-in app users cannot read or write it.
--
-- Idempotent: safe to run again after an upgrade.

create extension if not exists vector;            -- already present in public on Supabase
create schema if not exists kb;

create table if not exists kb.documents (
  id            bigint generated always as identity primary key,
  path          text unique not null,              -- stable key, e.g. pricing/plans.md
  title         text not null,
  audience      text not null check (audience in ('public', 'internal')),
  status        text not null check (status in ('draft', 'approved', 'retired')),
  topic         text,                              -- product | pricing | billing | support | brand | sales | ops
  owner         text,
  source        text,                              -- where the facts came from
  updated       date,
  review_by     date,                              -- served with a STALE flag after this date
  body          text not null default '',          -- markdown without front matter (source of truth)
  content_hash  text not null,
  version       int  not null default 1,
  created_by    text,
  approved_by   text,
  approved_at   timestamptz,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  ingested_at   timestamptz                         -- when the served chunks were last built
);

-- Every upload, edit, approval and retirement, with the text as it was.
create table if not exists kb.document_versions (
  id        bigint generated always as identity primary key,
  doc_id    bigint not null references kb.documents(id) on delete cascade,
  version   int not null,
  action    text not null,                          -- uploaded | edited | approved | retired | restored | imported
  actor     text,
  title     text not null,
  meta      jsonb not null default '{}'::jsonb,
  body      text not null,
  at        timestamptz not null default now()
);
create index if not exists document_versions_doc_idx on kb.document_versions (doc_id, id desc);

-- Chunks exist only for approved documents: drafts and retired docs are never indexed.
create table if not exists kb.chunks (
  id          bigint generated always as identity primary key,
  doc_id      bigint not null references kb.documents(id) on delete cascade,
  ord         int not null,
  heading     text not null,                        -- breadcrumb: "Doc title > H2 > H3"
  content     text not null,
  embedding   public.vector(1536),                  -- null until an embeddings key is configured
  tsv         tsvector generated always as (to_tsvector('english', heading || ' ' || content)) stored,
  unique (doc_id, ord)
);
create index if not exists chunks_embedding_idx on kb.chunks using hnsw (embedding public.vector_cosine_ops);
create index if not exists chunks_tsv_idx on kb.chunks using gin (tsv);

alter table kb.documents         enable row level security;
alter table kb.document_versions enable row level security;
alter table kb.chunks            enable row level security;

-- Keep the Supabase API roles out entirely.
revoke all on schema kb from public;
do $$
declare r text;
begin
  foreach r in array array['anon', 'authenticated'] loop
    if exists (select 1 from pg_roles where rolname = r) then
      execute format('revoke all on schema kb from %I', r);
      execute format('revoke all on all tables in schema kb from %I', r);
      execute format('revoke all on all functions in schema kb from %I', r);
    end if;
  end loop;
end $$;

-- Hybrid search: vector + keyword, fused by reciprocal rank. Status and audience
-- are enforced HERE, so no caller can forget the filter. Pass p_embedding = null
-- to search by keyword only (no embeddings key configured).
create or replace function kb.search(
  p_embedding public.vector(1536), p_query text, p_audiences text[], p_k int default 6
) returns table (doc_id bigint, path text, title text, heading text, content text, audience text,
                 updated date, review_by date, score float)
language sql stable security invoker
set search_path = kb, public
as $$
  with eligible as (
    select c.id, c.heading, c.content, c.embedding, c.tsv, d.id as doc_id, d.path, d.title, d.audience,
           d.updated, d.review_by
    from kb.chunks c join kb.documents d on d.id = c.doc_id
    where d.status = 'approved' and d.audience = any(p_audiences)
  ),
  vec as (
    select id, row_number() over (order by embedding <=> p_embedding) as r
    from eligible
    where p_embedding is not null and embedding is not null
    order by embedding <=> p_embedding limit 20
  ),
  q as (   -- any word may match (OR); chunks matching more words rank higher
    select websearch_to_tsquery('english', regexp_replace(trim(coalesce(p_query, '')), '\s+', ' or ', 'g')) as tq
  ),
  kw as (
    select e.id, row_number() over (order by ts_rank_cd(e.tsv, q.tq) desc) as r
    from eligible e, q where e.tsv @@ q.tq
    order by ts_rank_cd(e.tsv, q.tq) desc limit 20
  ),
  fused as (
    select coalesce(vec.id, kw.id) as id,
           coalesce(1.0 / (60 + vec.r), 0) + coalesce(1.0 / (60 + kw.r), 0) as score
    from vec full join kw on vec.id = kw.id
  )
  select e.doc_id, e.path, e.title, e.heading, e.content, e.audience, e.updated, e.review_by, f.score::float
  from fused f join eligible e on e.id = f.id
  order by f.score desc limit p_k;
$$;
revoke all on function kb.search(public.vector, text, text[], int) from public;
