-- Migration: ativar leitura pública e bloquear escrita anónima na tabela livros
-- Idempotente: pode ser executado várias vezes no Supabase SQL Editor.

alter table public.livros enable row level security;

drop policy if exists "Leitura publica livros" on public.livros;
create policy "Leitura publica livros"
    on public.livros for select
    using (true);

-- Sem policies de insert/update/delete para anon/authenticated:
-- apenas a service_role (SUPABASE_SECRET_KEY) no servidor consegue alterar registos.
