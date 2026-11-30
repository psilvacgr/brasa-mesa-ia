# Configurar o restaurante e o cardápio

No primeiro início, o estabelecimento pode entrar no painel e preparar seus totens. O cardápio começa vazio. Para receber pedidos, o operador importa um perfil JSON UTF-8 com o nome do restaurante e os produtos que oferece. Guarde o perfil real fora do checkout e faça cópias de segurança dele com acesso restrito.

## Criar um perfil

O perfil contém um objeto `settings` e uma lista `products`. Em `settings`, informe `restaurant_name`. Os campos opcionais são `assistant_name`, `promotion_title` e `promotion_description`. Uma lista `products` vazia permite configurar a identidade antes do cardápio.

| Campo de cada produto | Preenchimento |
| --- | --- |
| `id`, `name`, `category` | Obrigatórios. Use um ID estável para o prato, o nome que o cliente verá e uma categoria da casa, como “Massas”, “Cafés” ou “Sobremesas”. |
| `price_cents` | Obrigatório. Informe o preço inteiro em centavos de real. Por exemplo, `2350` representa R$ 23,50. |
| `description`, `ingredients`, `aliases` | Descrição, lista de ingredientes e nomes alternativos pelos quais os clientes pedem o item. |
| `allow_ingredient_removal` | Informe `false` para um prato de preparo fechado. O valor `true` permite retirar ingredientes cadastrados, sem alterar o preço. |
| `preparation_options` | Lista opcional de preparos com `id` e `label`. Uma massa pode oferecer queijo ralado, e um café pode ter opção descafeinada. Perfis anteriores podem usar o nome `drink_options`. |
| `available`, `promo_price_cents`, `badge` | Disponibilidade, preço promocional em centavos e texto de destaque. Use `available: false` para tirar um produto de venda. |
| `image` | Opcional. Use uma foto do estabelecimento, como `/menu-images/risoto.jpg`, ou o caminho de uma foto distribuída em `/images/`. Um produto sem foto é apresentado pelo nome e pelas informações do cardápio. |

O [arquivo de cafeteria](../examples/cafeteria.json) é um exemplo fictício completo, com um café e uma tapioca. Use uma cópia com permissão restrita para preparar seus dados. Endereço do servidor, senha de administrador, código de pareamento e chave da OpenAI têm fluxos próprios e não pertencem ao perfil.

## Validar e importar

Na raiz do projeto, com Python 3, valide o arquivo sem iniciar serviços ou alterar o banco:

```bash
read -r -p 'Caminho do perfil JSON neste computador: ' perfil
python3 server/restaurant.py "$perfil"
```

Com o serviço manual já em execução, rode os comandos abaixo na pasta do Compose. O JSON passa pela entrada padrão do contêiner. A primeira linha confere o perfil, a segunda o aplica no banco da instalação.

```bash
docker compose exec -T app python -m server.manage restaurant validate --file - < "$perfil" &&
docker compose exec -T app python -m server.manage restaurant import --file - < "$perfil"
```

Na instalação gerenciada, o instalador aceita `--restaurant-profile` com o caminho do arquivo no **servidor**. Para uma importação posterior:

```bash
sudo brasa restaurant --file "$perfil"
```

A importação atualiza os produtos pelo ID em uma única transação. Produtos omitidos, pedidos anteriores e configurações omitidas do estabelecimento são preservados. Ao alterar um produto, inclua seu registro completo para manter os campos opcionais desejados. Uma atualização da aplicação não reaplica o perfil. Confira o nome no painel, abra o cardápio e envie um pedido de teste à cozinha. Identifique o atendimento com uma mesa de 1 a 999 ou um código como `Balcao A` ou `P1`. Códigos aceitam até 12 caracteres ASCII entre letras, números, espaços, hífen e sublinhado, começando por letra ou número.

## Usar fotos próprias

O servidor lê fotos de `menu-images/` ao lado do banco. No contêiner, a pasta é `/data/menu-images/`. Use arquivos JPEG, PNG ou WebP de até 4 MiB, com nome iniciado por letra ou número, contendo somente letras ASCII, números, hífen ou sublinhado antes da extensão minúscula. O painel e os totens pareados obtêm as fotos do servidor.

Exemplo para uma instalação manual, rodado na pasta do Compose. Escolha um JPEG seu no computador que executa o comando. Ele ficará disponível como `/menu-images/risoto.jpg` para os clientes autenticados:

```bash
read -r -p 'Caminho do JPEG deste produto: ' foto
docker compose exec -T app sh -c 'umask 077; mkdir -p /data/menu-images && tmp=$(mktemp /data/menu-images/.foto-XXXXXX) && cat > "$tmp" && mv "$tmp" /data/menu-images/risoto.jpg' < "$foto"
```

Para recuperação completa, mantenha cópia das fotos e do perfil junto do backup do SQLite. O snapshot do banco contém as referências às fotos. Os arquivos de imagem ficam separados no volume.
