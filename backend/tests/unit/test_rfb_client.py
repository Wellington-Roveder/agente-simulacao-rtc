import httpx
import pytest
import respx

from app.core.config import Settings
from app.core.errors import RFBUnavailableError, RFBValidationError
from app.schemas.fiscal import (
    EstadoItemCalculo,
    ItemRegimeGeralInput,
    OperacaoRegimeGeralInput,
    OperacaoSimplesInput,
)
from app.services.rfb_client import RFBFiscalClient


@pytest.mark.asyncio
@respx.mock
async def test_calcular_regime_regular_sucesso_e_inconsistencia() -> None:
    settings = Settings(rfb_regular_url="http://rfb-regular.test/api")
    client = RFBFiscalClient(settings)

    mock_response = {
        "objetos": [
            {
                "nObj": 1,
                "estadoItem": "CALCULO_SIMULADO",
                "tribCalc": {
                    "IBSCBS": {
                        "CST": "200",
                        "cClassTrib": "200028",
                        "gIBSCBS": {"vBC": "1200.00", "vIBS": "0.48", "vCBS": "42.24"},
                    }
                },
            },
            {
                "nObj": 2,
                "estadoItem": "INCONSISTENCIA_ENTRADA",
                "erros": [
                    {
                        "code": "REG-011",
                        "title": "NCM não vinculada",
                        "pointer": "#/itens/1/ncm",
                        "detail": "NCM incompatível com cClassTrib",
                    }
                ],
            },
        ],
        "total": {"tribCalc": {"IBSCBSTot": {"vBCIBSCBS": "1200.00"}}},
    }

    respx.post(
        "http://rfb-regular.test/api/calculadora/observabilidade/regime-geral"
    ).mock(return_value=httpx.Response(200, json=mock_response))

    payload = OperacaoRegimeGeralInput(
        dhFatoGerador="2027-03-10T10:00:00-03:00",
        municipio=3550308,
        uf="SP",
        itens=[
            ItemRegimeGeralInput(
                numero=1,
                nbs="122011200",
                cst="200",
                cClassTrib="200028",
                baseCalculo=1200.00,
                aliquotasNominais={
                    "cbs": 8.8,
                    "ibsEstadual": 0.1,
                    "ibsMunicipal": 0.1,
                },
            ),
            ItemRegimeGeralInput(
                numero=2,
                ncm="02013000",
                cst="200",
                cClassTrib="200035",
                baseCalculo=80.00,
                aliquotasNominais={
                    "cbs": 8.8,
                    "ibsEstadual": 0.1,
                    "ibsMunicipal": 0.1,
                },
            ),
        ],
    )

    resultado = await client.calcular_regime_regular(payload)

    assert len(resultado.objetos) == 2
    assert resultado.objetos[0].estadoItem == EstadoItemCalculo.CALCULO_SIMULADO
    assert resultado.objetos[1].estadoItem == EstadoItemCalculo.INCONSISTENCIA_ENTRADA
    assert resultado.objetos[1].erros[0].code == "REG-011"


@pytest.mark.asyncio
@respx.mock
async def test_calcular_simples_nacional_sends_payload_and_parses_response() -> None:
    client = RFBFiscalClient(Settings(rfb_simples_url="http://rfb-sn.test/api"))
    route = respx.post(
        "http://rfb-sn.test/api/calculadora/observabilidade/simples-nacional"
    ).mock(return_value=httpx.Response(200, json={"objetos": [], "total": None}))
    payload = OperacaoSimplesInput(
        data="2027-03-10",
        itens=[
            {
                "baseCalculo": "100.00",
                "pIBSSN": "0.10",
                "pCBSSN": "0.90",
            }
        ],
    )

    resultado = await client.calcular_simples_nacional(payload)

    assert route.called
    assert route.calls.last.request.read()
    assert resultado.objetos == []


@pytest.mark.asyncio
@respx.mock
async def test_listar_atividades_simples_returns_catalog() -> None:
    client = RFBFiscalClient(Settings(rfb_simples_url="http://rfb-sn.test/api"))
    route = respx.get(
        "http://rfb-sn.test/api/calculadora/simples-nacional/atividades"
    ).mock(return_value=httpx.Response(200, json=[{"code": "01"}]))

    result = await client.listar_atividades_simples("2027-03-10")

    assert result == [{"code": "01"}]
    assert route.calls.last.request.url.params["data"] == "2027-03-10"


@pytest.mark.asyncio
@respx.mock
async def test_listar_atividades_network_error_is_translated() -> None:
    client = RFBFiscalClient(Settings(rfb_simples_url="http://rfb-sn.test/api"))
    respx.get("http://rfb-sn.test/api/calculadora/simples-nacional/atividades").mock(
        side_effect=httpx.ConnectError("offline")
    )

    with pytest.raises(RFBUnavailableError, match="consultar atividades SN"):
        await client.listar_atividades_simples("2027-03-10")


@pytest.mark.asyncio
@respx.mock
async def test_gerar_danfse_sends_xml_and_returns_pdf() -> None:
    client = RFBFiscalClient(Settings(rfb_danfse_url="http://danfse.test"))
    route = respx.post("http://danfse.test/api/danfse").mock(
        return_value=httpx.Response(200, content=b"%PDF-1.7")
    )

    result = await client.gerar_danfse_pdf("<NFSe>conteudo</NFSe>", canhoto=False)

    assert result == b"%PDF-1.7"
    assert route.calls.last.request.content == b"<NFSe>conteudo</NFSe>"
    assert route.calls.last.request.url.params["canhoto"] == "false"


@pytest.mark.asyncio
@respx.mock
async def test_gerar_danfse_network_error_is_translated() -> None:
    client = RFBFiscalClient(Settings(rfb_danfse_url="http://danfse.test"))
    respx.post("http://danfse.test/api/danfse").mock(
        side_effect=httpx.ConnectError("offline")
    )

    with pytest.raises(RFBUnavailableError, match="gerador DANFSe"):
        await client.gerar_danfse_pdf("<NFSe>conteudo</NFSe>")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "error"),
    [(422, RFBValidationError), (503, RFBUnavailableError)],
)
@respx.mock
async def test_rfb_status_codes_are_translated(
    status_code: int, error: type[Exception]
) -> None:
    client = RFBFiscalClient(Settings(rfb_regular_url="http://rfb.test/api"))
    respx.post("http://rfb.test/api/calculadora/observabilidade/regime-geral").mock(
        return_value=httpx.Response(status_code)
    )
    payload = OperacaoRegimeGeralInput(
        dhFatoGerador="2027-03-10T10:00:00-03:00",
        municipio=3550308,
        uf="SP",
        itens=[
            {
                "cst": "200",
                "cClassTrib": "200028",
                "baseCalculo": 100.0,
                "aliquotasNominais": {
                    "cbs": 8.8,
                    "ibsEstadual": 0.1,
                    "ibsMunicipal": 0.1,
                },
            }
        ],
    )

    with pytest.raises(error):
        await client.calcular_regime_regular(payload)


@pytest.mark.asyncio
@respx.mock
async def test_rfb_network_errors_are_translated() -> None:
    client = RFBFiscalClient(Settings(rfb_regular_url="http://rfb.test/api"))
    respx.post("http://rfb.test/api/calculadora/observabilidade/regime-geral").mock(
        side_effect=httpx.ConnectError("offline")
    )
    payload = OperacaoRegimeGeralInput(
        dhFatoGerador="2027-03-10T10:00:00-03:00",
        municipio=3550308,
        uf="SP",
        itens=[
            {
                "cst": "200",
                "cClassTrib": "200028",
                "baseCalculo": 100.0,
                "aliquotasNominais": {
                    "cbs": 8.8,
                    "ibsEstadual": 0.1,
                    "ibsMunicipal": 0.1,
                },
            }
        ],
    )

    with pytest.raises(RFBUnavailableError, match="Falha de rede"):
        await client.calcular_regime_regular(payload)
