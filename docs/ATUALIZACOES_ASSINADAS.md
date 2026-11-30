# Instalação gerenciada e versões assinadas

O servidor lê o repositório público por HTTPS. Para uma instalação gerenciada, o mantenedor precisa publicar ao menos uma tag de versão assinada e distribuir sua chave pública de lançamento por um canal independente. Enquanto isso, o gerenciador interrompe a instalação antes de baixar e executar uma versão. Não há chave privada de lançamento, senha do GitHub nem credencial de leitura a instalar no servidor.

## Preparar o servidor

1. Receba o bootstrap e a chave pública Ed25519 de lançamento. Confira a impressão digital da chave com o mantenedor por um canal independente. Usar apenas um arquivo e uma impressão digital retirados do mesmo repositório público não autentica a chave.
2. Antes de executar o bootstrap com privilégios administrativos, confira a integridade dos arquivos. Por exemplo, receba o SHA completo do commit por canal independente, use um checkout novo e limpo desse commit e confira o resultado de `git rev-parse HEAD`. Use o instalador e seus componentes desse mesmo checkout.
3. Em um diretório local de confiança, guarde a chave pública recebida como `brasa-release.pub`. O comando abaixo exibe a impressão digital para a conferência.

```bash
ssh-keygen -lf brasa-release.pub -E sha256
```

Depois da conferência, crie o arquivo de signatários no servidor. Ele deve pertencer ao administrador, conter uma linha por chave de publicação e usar o principal literal `brasa-release`. O segundo comando usa somente a chave pública.

```bash
sudo install -d -o root -g root -m 0700 /etc/brasa-mesa-ia
{ printf 'brasa-release '; cat brasa-release.pub; } | sudo tee /etc/brasa-mesa-ia/release-signers >/dev/null
sudo chown root:root /etc/brasa-mesa-ia/release-signers
sudo chmod 0600 /etc/brasa-mesa-ia/release-signers
```

Execute o instalador conforme o [guia de instalação](INSTALADOR_ATUALIZACOES.md). Ele seleciona a maior versão inteira `X.Y.Z` entre as tags `brasa-mesa-ia-vX.Y.Z`, verifica a assinatura, o nome contido na tag e o commit. Se a versão anunciada mudar durante a consulta, se a assinatura for inválida ou se o histórico divergir, a atualização para antes de trocar a aplicação. Uma versão inválida exige correção do mantenedor, sem recuo silencioso para outra tag.

## Publicar uma versão

O mantenedor deve manter a chave **privada** de lançamento fora do projeto, do servidor do restaurante e dos pacotes. Com o commit revisado e os testes concluídos, crie uma tag anotada e assinada, usando a numeração da nova versão. O exemplo usa a versão ilustrativa `1.2.3` e uma chave SSH local de lançamento. Em ambientes com agente SSH, o Git também aceita um arquivo de chave pública cuja chave privada correspondente esteja carregada no agente.

```bash
git -c gpg.format=ssh -c user.signingkey="$RELEASE_SIGNING_KEY" tag -s brasa-mesa-ia-v1.2.3 -m "Brasa Mesa IA 1.2.3" "$RELEASE_COMMIT"
git -c gpg.ssh.allowedSignersFile="$RELEASE_SIGNERS" verify-tag brasa-mesa-ia-v1.2.3
git push origin refs/tags/brasa-mesa-ia-v1.2.3
```

Use uma nova versão para cada publicação. Para trocar a chave, distribua e confirme a nova chave pública por canal independente, atualize os signatários no servidor e remova chaves desautorizadas antes de retomar atualizações.

## Atualizar ou migrar

Na instalação nova, o agendamento do servidor começa desligado. Para verificar e aplicar uma atualização assinada, use `sudo brasa update`. Para ativar o agendamento, use `sudo brasa auto-update on` após a instalação validada. Use `sudo brasa auto-update off` para desligá-lo. A permissão para atualizações automáticas fica salva localmente. O cliente Raspberry recebe os pacotes do servidor pareado e tem seu próprio agendamento.

Em instalações anteriores que ainda seguem a branch `main` via SSH, desative primeiro o timer do gerenciador antigo com `sudo brasa auto-update off`. Faça um backup local da configuração e do banco segundo o [guia de operação](OPERACAO.md), guarde o volume e os arquivos de estado existentes e instale manualmente o bootstrap autenticado conforme os passos acima. O novo gerenciador migra a origem conhecida do espelho Git para HTTPS, sem usar ou apagar a chave SSH antiga. Depois da validação, o administrador pode revogar a antiga chave de leitura no GitHub. A migração não habilita automaticamente o timer anterior.

Se o histórico público tiver sido saneado e reescrito, a ancestralidade da instalação antiga poderá divergir. Confirme **independentemente** com o mantenedor o SHA completo do commit da nova versão assinada e confira o backup. Já com o novo gerenciador instalado, uma migração manual pode aprovar **apenas esse SHA**, mas ainda exige a tag assinada pela chave local. O exemplo lê a revisão informada pelo administrador.

```bash
read -r -p 'SHA completo da versão assinada confirmada: ' RELEASE_COMMIT
sudo brasa update --accept-history-change "$RELEASE_COMMIT"
sudo brasa status
```

Uma divergência inesperada deve ser investigada antes da migração. As verificações da aplicação, a janela sem atendimento e os mecanismos de recuperação continuam ativos.
