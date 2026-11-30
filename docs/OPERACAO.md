# Operação e recuperação

## Instalação gerenciada

Se a instalação foi adotada pelo gerenciador do GitHub, use `sudo brasa status`, `sudo brasa update` e `sudo brasa rollback`, conforme [instalador e atualizações](INSTALADOR_ATUALIZACOES.md). O retorno manual troca código e conserva o banco atual, cria um snapshot antes da tentativa e pausa o timer após o retorno bem-sucedido. Reative com `sudo brasa auto-update on` quando a correção estiver disponível. As credenciais ficam em `/etc/brasa-mesa-ia/server.env`; os checkouts Git e as gerações ficam separados dos dados persistentes.

Os comandos Compose deste documento são para a instalação manual. Em uma instalação gerenciada, o diretório de execução é `/opt/brasa-mesa-ia/runtime`, e os arquivos Compose e overrides devem ser usados em conjunto conforme o gerenciador. Não use o checkout antigo para subir outra instância depois da adoção.

## Comandos cotidianos

Execute na raiz do projeto no servidor:

```bash
docker compose ps
docker compose logs --tail=100 app
docker compose exec -T app python -m server.manage status
```

Com a opção Caddy, use os dois arquivos Compose para operações que também incluam o proxy:

```bash
docker compose -f compose.yaml -f compose.https.yaml ps
docker compose -f compose.yaml -f compose.https.yaml logs --tail=80 caddy
```

O backend usa um processo Uvicorn e o volume `brasa_data`. Não use `docker compose down -v`: a opção `-v` remove os volumes e seus dados.

## Administrador e dispositivos

Para redefinir a senha, use o terminal do servidor:

```bash
read -r -p 'Login do administrador: ' login
docker compose exec app python -m server.manage admin reset-password --username "$login"
```

A senha é solicitada de forma interativa. Para substituir um totem, revogue o dispositivo antigo no painel e gere um código de pareamento novo. Não copie a credencial de um dispositivo para outro.

## Backup consistente

O banco pode estar em modo WAL. Copiar somente o arquivo `.sqlite3` enquanto ele está em uso não é o procedimento de backup deste projeto. O comando utiliza a API de backup do SQLite para produzir um snapshot consistente e exporta o resultado para uma pasta do host:

```bash
bash deploy/backup.sh
```

O arquivo exportado fica em `backups/`, com permissão restrita e nome contendo horário UTC. Faça uma cópia protegida fora desse servidor. Backups contêm dados operacionais e autenticação; não devem ser enviados ao GitHub nem ao pacote do Raspberry.

Guarde também o [perfil do restaurante e suas fotos](PERFIL_DO_RESTAURANTE.md). O backup SQLite cobre o banco.

Também é possível criar um snapshot manual dentro do volume:

```bash
docker compose exec -T app python -m server.manage backup --output /data/backups/manual.sqlite3
```

Use um nome novo em cada execução e exporte-o antes de depender desse backup para recuperação do volume.

## Restaurar um snapshot

Primeiro faça um backup do estado atual. Separe o arquivo desejado na pasta `backups` do host e confirme o nome exato. O exemplo abaixo usa `backup-escolhido.sqlite3`; substitua-o pelo arquivo selecionado.

Prepare uma pasta de leitura restrita ao UID do aplicativo. Os comandos abaixo copiam somente o snapshot selecionado; o backup original continua guardado na pasta do operador:

```bash
sudo install -d -m 0700 -o 10001 -g 10001 /var/tmp/brasa-restore
sudo install -m 0400 -o 10001 -g 10001 backups/backup-escolhido.sqlite3 /var/tmp/brasa-restore/backup-escolhido.sqlite3
```

Pare a aplicação antes de restaurar; o proxy pode permanecer ligado e apresentar indisponibilidade temporária:

```bash
docker compose stop app
docker compose run --rm --no-deps -v /var/tmp/brasa-restore:/restore:ro app python deploy/restore_db.py /restore/backup-escolhido.sqlite3
```

O primeiro comando de restauração só valida o snapshot e não altera o banco. Depois de conferir a validação, aplique com a aplicação ainda parada:

```bash
docker compose run --rm --no-deps -v /var/tmp/brasa-restore:/restore:ro app python deploy/restore_db.py /restore/backup-escolhido.sqlite3 --apply --service-stopped
docker compose up -d app
docker compose ps
```

A rotina valida a integridade e as tabelas, preserva o banco anterior como um snapshot `before-restore`, prepara um arquivo temporário e substitui o destino. A opção `--service-stopped` é a confirmação operacional de que nenhum outro processo está usando o banco; não a utilize com a aplicação em execução.

O contêiner usa UID 10001 e precisa conseguir ler o arquivo montado em `/restore`. A pasta preparada acima resolve esse acesso sem executar a aplicação como root. Depois de confirmar a recuperação, remova a cópia temporária de restauração conforme a política de retenção do servidor; mantenha os backups originais.

## Atualizar

1. Execute os testes e homologue a nova versão em ambiente separado.
2. Gere um backup consistente.
3. Registre o commit e a imagem em uso.
4. No fluxo gerenciado, aplique a versão pelo procedimento de [atualizações assinadas](ATUALIZACOES_ASSINADAS.md). No fluxo manual, obtenha por canal independente o SHA completo do commit aprovado. Use uma cópia limpa dessa revisão para construir a imagem.

```bash
read -r -p 'SHA completo aprovado para a atualização: ' revisao
[[ "$revisao" =~ ^[0-9a-f]{40}$ ]] || exit 1
test -z "$(git status --porcelain)" || exit 1
git fetch origin || exit 1
git switch --detach "$revisao" || exit 1
test "$(git rev-parse HEAD)" = "$revisao" || exit 1
docker compose build app
docker compose up -d app
docker compose ps
```

Em produção, faça a atualização a partir de uma revisão aprovada, sem alterações locais pendentes. É possível definir `BRASA_IMAGE_TAG` no `.env` para identificar a imagem com a revisão escolhida e preservar a imagem anterior antes da troca.

## Voltar à versão anterior

Reutilize a imagem da revisão anterior, sem reconstruí-la por cima. Se houve mudança no formato dos dados, só faça a reversão junto com um snapshot compatível e com a aplicação parada. Alterações novas de dados feitas depois do snapshot não aparecerão em uma restauração antiga; registre essa decisão antes da recuperação.

No retorno, confira o volume e a revisão da aplicação antes de reabrir o atendimento.
