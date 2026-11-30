# HTTPS por IPv4 público

O servidor pode atender sem domínio pelo IPv4 público do restaurante. Escolha a porta HTTPS de acordo com a rede local e informe o mesmo endereço ao Raspberry. O proxy Caddy usa certificados de curta duração para IP e o desafio HTTP da autoridade certificadora. A porta TCP 80 precisa permanecer acessível durante a emissão e as renovações. O backend continua restrito ao loopback.

## Configurar

1. Siga a [instalação Linux](INSTALACAO_LINUX.md) para obter a revisão aprovada, preparar o volume e criar seu administrador. Se o volume já existir, use os dados e o administrador atuais.
2. No arquivo privado `.env`, informe seu IPv4 em `BRASA_IP`, a porta pública em `BRASA_HTTPS_PORT` e a origem exata em `PUBLIC_BASE_URL`. A porta precisa constar na URL quando for diferente de 443. Mantenha `MESA_DEVELOPMENT=0`. Para a opção IP, o Compose usa 8443 se `BRASA_HTTPS_PORT` permanecer vazia.
3. Confira os listeners do host, as portas publicadas pelos contêineres, as reservas do Swarm (se ativo), as regras de firewall e o encaminhamento NAT. A porta 80 e a porta HTTPS escolhida devem estar livres para o Caddy e acessíveis ao público. Se há um proxy em uso nessas portas, use a integração com o proxy existente descrita no guia Linux.

## Primeira inicialização

Na raiz do projeto, depois de preencher o ambiente e preparar o aplicativo, execute:

```bash
sudo bash deploy/start-ip.sh
```

O script confere a origem, as portas e a configuração do Caddy antes de iniciar a aplicação. Ele identifica o proxy interno do projeto para que a aplicação reconheça a origem das requisições. Se precisar modificar o arquivo de ambiente para registrar o proxy confiável, preserva uma cópia de segurança desse arquivo.

Para consultar os serviços e a emissão do certificado:

```bash
docker compose -f compose.yaml -f compose.ip.yaml ps
docker compose -f compose.yaml -f compose.ip.yaml logs --tail=80 caddy_ip
```

De outro equipamento com acesso ao restaurante, valide a origem configurada:

```bash
read -r -p 'Origem HTTPS do restaurante, com porta quando aplicável: ' origem
curl --fail --show-error "${origem%/}/healthz"
```

Abra a mesma origem no navegador e confira o certificado e o login. A emissão automática depende das condições da rede e da autoridade certificadora. Mantenha os volumes de certificados entre reinícios. Se o IP interno do contêiner Caddy mudar, confira o `FORWARDED_ALLOW_IPS` como no [guia Linux](INSTALACAO_LINUX.md).

## Parear e operar

Depois de [importar o cardápio](PERFIL_DO_RESTAURANTE.md), gere um código no painel e siga a [instalação do Raspberry](RASPBERRY.md). Nas operações de manutenção que incluem o proxy, use `-f compose.yaml -f compose.ip.yaml`. O modo domínio usa outro arquivo de proxy.

[Certificados para endereços IP do Let's Encrypt](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability/) · [Configuração ACME no Caddy](https://caddyserver.com/docs/caddyfile/directives/tls#acme)
