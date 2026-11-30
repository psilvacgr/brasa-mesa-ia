# Instalação em servidor Linux

Este guia cobre a instalação manual a partir de uma cópia de código revisada. Para a instalação gerenciada ou adoção de uma instalação existente, consulte o [instalador](INSTALADOR_ATUALIZACOES.md) e os [requisitos de confiança dos lançamentos](ATUALIZACOES_ASSINADAS.md).

Este procedimento prepara uma instalação independente. Antes de executar em produção, defina o servidor, usuário/porta SSH e domínio; verifique se já existe um proxy nas portas 80 e 443.

Para usar um IPv4 público com certificado e porta escolhida, siga [ACESSO_POR_IP.md](ACESSO_POR_IP.md). Essa opção usa seu próprio arquivo Compose e mantém HTTPS e autenticação.

## Pré-requisitos

- Servidor Linux com Docker Engine e o plugin Docker Compose instalados pelo procedimento oficial da distribuição.
- Acesso HTTPS ao repositório público para obter o código.
- Domínio com DNS apontando para o servidor, quando a opção Caddy for usada.
- Acesso HTTPS de saída para a OpenAI e acesso de rede dos totens ao domínio.

Referências: [instalação do Docker](https://docs.docker.com/engine/install/), [plugin Compose](https://docs.docker.com/compose/install/linux/) e [HTTPS automático do Caddy](https://caddyserver.com/docs/automatic-https).

Se o Docker exigir permissão administrativa, execute os comandos `docker` deste guia com `sudo`. Não é necessário mudar permissões do socket para realizar a instalação.

Antes de usar as portas públicas selecionadas, confira contêineres e serviços existentes:

```bash
sudo docker ps --format 'table {{.Names}}\t{{.Ports}}'
sudo docker info --format '{{.Swarm.LocalNodeState}}'
sudo docker service ls --format 'table {{.Name}}\t{{.Ports}}'
```

O último comando é necessário quando o Swarm estiver ativo e deve ser executado em um nó gerente. Portas publicadas por serviços Swarm podem atender também em nós sem uma tarefa local; a listagem de contêineres e o `ss` sozinhos não bastam para escolher portas. Consulte o [roteamento de entrada do Swarm](https://docs.docker.com/engine/swarm/ingress/). Esta aplicação pode usar um projeto Compose independente; não remova os serviços existentes do Portainer ou de outros sistemas.

## 1. Obter e configurar

Para instalar manualmente, obtenha por um canal de confiança o SHA completo da revisão aprovada. A configuração abaixo só começa depois de verificar esse identificador em um clone novo. Para implantações mantidas pelo gerenciador, use o [procedimento de assinatura e verificação](ATUALIZACOES_ASSINADAS.md).

```bash
read -r -p 'SHA completo da revisão aprovada: ' revisao
[[ "$revisao" =~ ^[0-9a-f]{40}$ ]] || exit 1
git clone --no-checkout https://github.com/psilvacgr/brasa-mesa-ia.git || exit 1
cd brasa-mesa-ia || exit 1
git switch --detach "$revisao" || exit 1
test "$(git rev-parse HEAD)" = "$revisao" || exit 1
umask 077
cp .env.example .env
chmod 600 .env
```

Use um método de acesso ao repositório aprovado para o servidor. Não coloque credenciais GitHub em URLs, comandos ou no repositório.

Edite `.env` no servidor e defina:

| Variável | Valor |
| --- | --- |
| `PUBLIC_BASE_URL` | Origem pública exata, por exemplo `https://brasa.example.org` |
| `MESA_DEVELOPMENT` | `0` em produção |
| `OPENAI_API_KEY` | Chave opcional para voz e IA, configurada somente neste servidor |
| `BRASA_DOMAIN` | Mesmo hostname, sem protocolo nem caminho; usado pelo Caddy |
| `BRASA_HTTPS_PORT` | Porta HTTPS externa. Preencha com a porta de `PUBLIC_BASE_URL` quando diferente de 443 no modo DNS ou de 8443 no modo IP. |
| `ACME_EMAIL` | Contato opcional para certificados do Caddy |
| `BRASA_HTTP_PORT` | Porta de loopback do backend, com padrão técnico `8080` |

Se for ativar voz, configure a chave da conta OpenAI do restaurante diretamente no servidor. O `.env` real não entra na imagem nem no Git.

O arquivo de exemplo permite sobrescrever os modelos e a voz da integração com a OpenAI. Confira a disponibilidade na conta do estabelecimento. A transcrição usa um glossário curto, limitado a 900 caracteres.

## 2. Construir e criar o administrador

```bash
docker compose build app
docker compose run --rm --user 0:0 --cap-add CHOWN --cap-add FOWNER --cap-add DAC_OVERRIDE app python deploy/init_data.py
read -r -p 'Login do novo administrador: ' login
docker compose run --rm app python -m server.manage admin create --username "$login"
```

O último comando solicita a senha sem mostrá-la. Não existe senha padrão; não coloque a senha como argumento ou dentro do `.env`. O aplicativo utiliza o UID/GID `10001`, com volume de dados separado e sistema de arquivos da imagem somente para leitura.

## 3A. Usar o Caddy incluído

Use esta opção quando a porta 80 e a porta HTTPS da origem estiverem disponíveis para esta aplicação. A emissão para domínio pode exigir também acesso à porta 443, conforme o desafio usado. O Caddy obtém e renova o certificado para o domínio configurado; o DNS precisa estar correto e as portas devem alcançar o contêiner.

```bash
docker compose -f compose.yaml -f compose.https.yaml up -d
docker compose -f compose.yaml -f compose.https.yaml ps
```

Abra a origem definida em `PUBLIC_BASE_URL`, faça login e confira a tela de configurações. As visitas HTTP são redirecionadas para HTTPS pelo proxy. Os volumes do Caddy preservam seus certificados.

Para que os limites de tentativas identifiquem o IP do visitante, configure também o proxy confiável. Consulte o IP do contêiner Caddy na rede deste projeto:

```bash
docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(docker compose -f compose.yaml -f compose.https.yaml ps -q caddy)"
```

Inclua somente esse IP em `FORWARDED_ALLOW_IPS` no `.env`, junto dos loopbacks já presentes, e recrie o backend:

```bash
docker compose up -d app
```

Não use `*`. Se o proxy for recriado com outro IP, atualize essa configuração. Sem esse ajuste, o login continua protegido, mas visitantes do mesmo proxy compartilham o limite de tentativas. Em uma operação maior, fixe a rede e o endereço do proxy conforme o planejamento de rede do servidor.

## 3B. Usar Nginx ou outro proxy existente

Não inicie o Caddy se o servidor já possui proxy. Suba apenas o backend:

```bash
docker compose up -d app
docker compose ps
```

O serviço escuta apenas em `127.0.0.1:8080` no host, ou na porta definida em `BRASA_HTTP_PORT`. Adapte [nginx.conf.example](../deploy/nginx.conf.example) no proxy existente, usando o domínio e o certificado administrados nesse servidor. Preserve o cabeçalho `Host` e encaminhe as requisições para essa porta de loopback.

O exemplo Nginx não instala certificados, não altera sites existentes e não deve substituir a configuração geral do servidor. Confira a sintaxe antes de recarregar o serviço Nginx.

Defina `FORWARDED_ALLOW_IPS` com o endereço de origem real do proxy visto pelo contêiner. Em Docker, ele pode ser o gateway da bridge em vez de `127.0.0.1`. Confie apenas nesse proxy administrado; não habilite confiança global em cabeçalhos encaminhados.

## 4. Importar o cardápio

Prepare o [perfil do restaurante](PERFIL_DO_RESTAURANTE.md) e importe-o na aplicação em execução. Confira no painel o nome do estabelecimento, as categorias e os preços. Uma base existente conserva os produtos e pedidos já cadastrados.

## Verificação inicial

```bash
docker compose ps
docker compose exec -T app python -m server.manage status
docker compose logs --tail=80 app
```

O estado do contêiner deve ficar saudável. A rota `/healthz` informa disponibilidade sem expor credenciais. O status da OpenAI indica configuração; o teste real é iniciar uma conversa pelo navegador e ouvir a resposta.

Em **Configurações → Totens do restaurante**, gere um código para cada mesa e conclua o [pareamento do Raspberry](RASPBERRY.md). Não reutilize uma credencial administrativa nos totens.

## Teste local de desenvolvimento

Somente para desenvolvimento no próprio computador, configure `PUBLIC_BASE_URL=http://localhost:8080` e `MESA_DEVELOPMENT=1` em um arquivo local ignorado pelo Git. O modo de desenvolvimento não deve ser usado como atalho para publicar o serviço em HTTP na internet ou na rede do restaurante.

Antes de liberar a operação, faça um pedido e confira a cozinha seguindo o [roteiro de homologação](HOMOLOGACAO.md).
