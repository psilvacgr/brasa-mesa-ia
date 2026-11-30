# Segurança operacional

O código e os exemplos são públicos. Mantenha os endereços e usuários de cada instalação, as credenciais e os dados de atendimento somente nos equipamentos administrados pelo operador.

## Credenciais

- O gerenciador lê o repositório público por HTTPS. A chave pública de confiança para lançamentos é instalada por um canal independente. Guarde a chave privada de assinatura fora do repositório e dos equipamentos clientes.
- O gerenciador verifica a assinatura da versão antes da troca. Habilite as atualizações automáticas somente depois de validar a instalação e a identidade do publicador. Consulte [versões assinadas e migração](docs/ATUALIZACOES_ASSINADAS.md).
- A chave da OpenAI fica no ambiente do servidor Linux.
- Senhas administrativas são definidas por entrada interativa e armazenadas como hashes.
- Sessões administrativas usam cookies de prazo limitado; não devem ser salvas em URLs ou no armazenamento JavaScript do navegador.
- O código temporário de pareamento é gerado pelo administrador e usado uma vez.
- A credencial final de cada dispositivo é guardada localmente depois do pareamento, com acesso restrito e possibilidade de revogação.

Mantenha fora dos commits, issues e pacotes os arquivos de ambiente preenchidos, configurações de dispositivos pareados, bancos, backups, certificados privados e logs de atendimento. Use endereços reservados e usuários fictícios nos exemplos.

## Rede e autorização

Use HTTPS válido no servidor. O backend Docker é publicado somente no loopback do host e deve ficar atrás do proxy escolhido. O cliente Raspberry também escuta apenas em loopback. Não desabilite a validação de certificados para contornar falhas de configuração.

A API valida a identidade e a propriedade do atendimento em cada operação. Ocultar botões no totem não é a barreira de autorização; endpoints administrativos permanecem bloqueados para credenciais de dispositivo.

## Incidentes

Se uma credencial de dispositivo for exposta, revogue o dispositivo no painel e faça novo pareamento. Se uma chave permanente ou senha administrativa for exposta, altere-a no serviço correspondente e atualize o servidor por canal seguro. Relate defeitos de segurança de forma privada ao responsável pelo projeto, sem publicar segredos ou dados de atendimento.

## Ambientes

O modo de desenvolvimento em HTTP é restrito ao teste local. A instalação Linux e o Site do ChatGPT possuem dados e autenticação independentes. A desativação ou migração do Site antigo exige uma decisão posterior à homologação.
