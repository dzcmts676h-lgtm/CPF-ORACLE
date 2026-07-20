import asyncio
import aiohttp
import re
import logging
from typing import List, Tuple, Dict, Any

# Configuração de logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# Constantes para o Portal da Transparência
PORTAL_BASE = "https://portaldatransparencia.gov.br"
SEARCH_URL = "https://portaldatransparencia.gov.br/pessoa-fisica/busca/lista"

# Cabeçalhos para simular uma requisição de navegador
API_HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
    "Referer": f"{PORTAL_BASE}/pessoa-fisica/busca/lista",
    "Origin": PORTAL_BASE,
    "X-Requested-With": "XMLHttpRequest",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Content-Type": "application/json; charset=UTF-8",
}

# --- Funções de cálculo de CPF ---
def _calc_digit(partial: str, weight: int) -> int:
    soma = sum(int(d) * w for d, w in zip(partial, range(weight, 1, -1)))
    resto = soma % 11
    return 0 if resto < 2 else 11 - resto

def calculate_cpf_digits(nine_digits: str) -> str:
    nine_digits = ''.join(filter(str.isdigit, nine_digits))
    if len(nine_digits) != 9:
        raise ValueError("Os 9 primeiros dígitos devem ser numéricos e ter 9 caracteres.")

    first_digit = _calc_digit(nine_digits, 10)
    ten_digits = nine_digits + str(first_digit)
    second_digit = _calc_digit(ten_digits, 11)

    return f"{first_digit}{second_digit}"

def format_cpf(cpf: str) -> str:
    cpf = ''.join(filter(str.isdigit, cpf))
    if len(cpf) == 11:
        return f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}"
    return cpf

# --- Geração de candidatos de CPF --- 
def generate_candidates(mask: str) -> List[str]:
    cleaned_mask = re.sub(r'[^X0-9]', '', mask)
    if len(cleaned_mask) != 9:
        logging.error(f"Máscara inválida. Deve conter 9 dígitos ou 'X' para os primeiros 9 caracteres. Máscara fornecida: {mask}")
        return []

    candidates = []
    for i in range(1000):
        prefix = str(i).zfill(3)
        current_nine_digits = ""
        prefix_idx = 0
        
        for char_mask in cleaned_mask:
            if char_mask == 'X':
                if prefix_idx < 3:
                    current_nine_digits += prefix[prefix_idx]
                    prefix_idx += 1
                else:
                    # Se a máscara tem mais de 3 'X's, preenche com 0s ou ignora se já usou o prefixo
                    current_nine_digits += '0' # Ou pode ser um erro, dependendo da regra
            else:
                current_nine_digits += char_mask

        # Garante que current_nine_digits tem 9 caracteres
        if len(current_nine_digits) != 9:
            continue # Pula se a geração resultou em um número de dígitos incorreto

        try:
            dv = calculate_cpf_digits(current_nine_digits)
            full_cpf = current_nine_digits + dv
            candidates.append(full_cpf)
        except ValueError as e:
            logging.error(f"Erro ao calcular dígitos para {current_nine_digits}: {e}")

    logging.info(f"Total de candidatos gerados: {len(candidates)}")
    return candidates

# --- Consulta ao Portal da Transparência com retries ---
async def query_portal(session: aiohttp.ClientSession, cpf: str, search_name: str = "") -> tuple[bool, str, dict]:
    data_payload = {
        "termo": cpf,
        "pagina": 1,
        "tamanhoPagina": 1, # Reduzir o tamanho da página para 1
    }
    max_retries = 3
    for attempt in range(max_retries):
        try:
            async with session.post(SEARCH_URL, headers=API_HEADERS, json=data_payload, timeout=15) as response:
                logging.debug(f"Requisição POST para {response.url} com payload {data_payload} - Status: {response.status}")
                if response.status == 200:
                    try:
                        data = await response.json()
                    except aiohttp.ContentTypeError:
                        logging.error(f"Erro: Resposta não é JSON para {format_cpf(cpf)}. Status: {response.status}. Resposta: {await response.text()}")
                        return (False, "", {})
                    total = data.get("totalRegistros", 0)
                    records = data.get("registros", [])
                    if not records and total > 0: # Se não há registros mas o total é > 0, algo está errado
                        logging.warning(f"Nenhum registro retornado para {format_cpf(cpf)}, mas totalRegistros é {total}. Resposta completa: {data}")
                        return (False, "", {})
                    
                    if records:
                        raw_name = records[0].get("nome", "")
                        name = raw_name.title() if raw_name else ""
                        if search_name.lower() in name.lower():
                            return (True, name, records[0])
                    else:
                        logging.debug(f"Nenhum registro encontrado para CPF {format_cpf(cpf)}")
                        return (False, "", {})
                elif response.status == 429: # Too Many Requests
                    logging.warning(f"URL da requisição: {response.url}")
                    logging.warning(f"Aguardando para retry (429) para {format_cpf(cpf)}... Tentativa {attempt + 1}/{max_retries}")
                    wait_time = (attempt + 1) * 2
                    await asyncio.sleep(wait_time)
                else:
                    logging.error(f"Erro HTTP {response.status} para {format_cpf(cpf)}. URL da requisição: {response.url}. Resposta: {await response.text()}")
                    return (False, "", {})
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            if attempt == max_retries - 1:
                logging.error(f"Erro persistente na requisição para {format_cpf(cpf)}: {e}")
            else:
                logging.warning(f"Erro temporário na requisição para {format_cpf(cpf)}: {e}. Tentando novamente... Tentativa {attempt + 1}/{max_retries}")
                await asyncio.sleep(2)
    return (False, "", {})

# --- Função principal --- 
async def main():
    # Banner e informações da ferramenta
    print("\033[1;36m" + """
███╗   ███╗ █████╗ ███╗   ██╗███████╗██╗   ██╗    ██████╗  ██████╗ ███████╗ ██████╗██╗    ██╗
████╗ ████║██╔══██╗████╗  ██║██╔════╝██║   ██║   ██╔═══██╗██╔═══██╗██╔════╝██╔════╝██║    ██║
██╔████╔██║███████║██╔██╗ ██║█████╗  ██║   ██║   ██║   ██║██║   ██║█████╗  ██║     ██║ █╗ ██║
██║╚██╔╝██║██╔══██║██║╚██╗██║██╔══╝  ██║   ██║   ██║   ██║██║   ██║██╔══╝  ██║     ██║███╗██║
██║ ╚═╝ ██║██║  ██║██║ ╚████║███████╗╚██████╔╝   ╚██████╔╝╚██████╔╝███████╗╚██████╗╚███╔███╔╝
╚═╝     ╚═╝╚═╝  ╚═╝╚═╝  ╚═══╝╚══════╝ ╚═════╝     ╚═════╝  ╚═════╝ ╚══════╝ ╚═════╝ ╚══╝╚══╝ 
""" + "\033[0m")
    print("\033[1;33m" + "=================================================================================================" + "\033[0m")
    print("\033[1;32m" + "                                 MANUS CPF ORACLE" + "\033[0m")
    print("\033[1;32m" + "          Descubra CPFs no Portal da Transparência com filtros avançados" + "\033[0m")
    print("\033[1;33m" + "=================================================================================================" + "\033[0m")

    mask = input("\033[1;34mDigite a máscara do CPF (ex: XXX.123.456-XX, use X para dígitos desconhecidos): \033[0m").strip()
    search_name = input("\033[1;34mDigite o nome ou sobrenome para filtrar (opcional): \033[0m").strip()

    print(f"\n\033[1;35mGerando candidatos para a máscara: {mask}\033[0m")
    cpf_candidates = generate_candidates(mask)

    if not cpf_candidates:
        print("\033[1;31mNenhum candidato de CPF válido gerado. Verifique a máscara.\033[0m")
        return

    print("\033[1;35mIniciando busca no Portal da Transparência...\033[0m")
    found_cpfs = []

    async with aiohttp.ClientSession() as session:
        tasks = [query_portal(session, cpf, search_name) for cpf in cpf_candidates]
        for i, task in enumerate(asyncio.as_completed(tasks)):
            is_found, name, details = await task
            if is_found:
                found_cpfs.append((cpf_candidates[i], name, details))
            
            # Atualiza o progresso
            if (i + 1) % 100 == 0 or (i + 1) == len(cpf_candidates):
                print(f"\033[1;33mProgresso: {i + 1}/{len(cpf_candidates)} CPFs verificados.\033[0m")

    print("\n\033[1;33m=================================================================================================" + "\033[0m")
    print("\033[1;32mResultados da Busca:\033[0m")
    print("\033[1;33m=================================================================================================" + "\033[0m")

    if found_cpfs:
        for cpf, name, details in found_cpfs:
            print(f"\033[1;32mCPF Encontrado: {format_cpf(cpf)} - Nome: {name}\033[0m")
            # Adicionar mais detalhes se desejar, como data de nascimento, etc.
            # print(f"  Detalhes: {details}")
    else:
        print("\033[1;31mNenhum CPF encontrado para os critérios fornecidos.\033[0m")

    print("\033[1;33m=================================================================================================" + "\033[0m")

if __name__ == "__main__":
    asyncio.run(main())
