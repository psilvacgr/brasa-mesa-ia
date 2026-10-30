# Segurança operacional

Este projeto deve ser mantido em repositório privado. O servidor é o local das credenciais permanentes; os pacotes distribuídos aos totens são construídos sem configurações preenchidas ou dados operacionais.

## Credenciais

- A autorização GitHub do instalador usa uma deploy key somente de leitura, guardada no servidor em `/etc/brasa-mesa-ia/github_deploy_key`. A chave pública pode ser cadastrada no repositório; a privada nunca é enviada ao Raspberry, ao navegador ou aos pacotes.
- O host SSH do GitHub é verificado por sua chave oficial; o instalador não desativa essa verificação nem aceita mudanças silenciosas de histórico da branch.
- A chave da OpenAI fica no ambiente do servidor Linux.
- Senhas administrativas são definidas por entrada interativa e armazenadas como hashes.
- Sessões administrativas usam cookies de prazo limitado; não devem ser salvas em URLs ou no armazenamento JavaScript do navegador.
- O código temporário de pareamento é gerado pelo administrador e usado uma vez.
- A credencial final de cada dispositivo é guardada localmente depois do pareamento, com acesso restrito e possibilidade de revogação.

Não inclua `.env` preenchido, arquivos de configuração já pareados, bancos, backups, certificados privados ou logs com dados de clientes em commits, issues ou pacotes de distribuição. O fato de o repositório ser privado não torna adequado armazenar segredos nele.

## Rede e autorização

Use HTTPS válido no servidor. O backend Docker é publicado somente no loopback do host e deve ficar atrás do proxy escolhido. O cliente Raspberry também escuta apenas em loopback. Não desabilite a validação de certificados para contornar falhas de configuração.

A API valida a identidade e a propriedade do atendimento em cada operação. Ocultar botões no totem não é a barreira de autorização; endpoints administrativos permanecem bloqueados para credenciais de dispositivo.

## Incidentes

Se uma credencial de dispositivo for exposta, revogue o dispositivo no painel e faça novo pareamento. Se uma chave permanente ou senha administrativa for exposta, altere-a no serviço correspondente e atualize o servidor por canal seguro. Relate defeitos de segurança de forma privada ao responsável pelo projeto, sem publicar segredos ou dados de atendimento.

## Ambientes

O modo de desenvolvimento em HTTP é restrito ao teste local. A instalação Linux e o Site do ChatGPT possuem dados e autenticação independentes. A desativação ou migração do Site antigo exige uma decisão posterior à homologação.
