import { useRef, useState } from "react";
import { Download, FileUp, X } from "lucide-react";

const maxFiles=10;
const maxFileBytes=10*1024*1024;
const maxTotalBytes=20*1024*1024;
const template="data:text/csv;charset=utf-8,"+encodeURIComponent(
  "\ufeffsku;descricao;marca;referencia;ean;unidade;embalagem;quantidade_por_embalagem;quantidade;preco_unitario;moeda;cnpj;frete;desconto\r\n"
);

function money(value, currency) {
  return value==null || !currency ? "—" : new Intl.NumberFormat("pt-BR",{
    style:"currency",currency,maximumFractionDigits:4,
  }).format(value);
}

function source(offer) {
  return [offer.arquivo, offer.aba && `Aba ${offer.aba}`, offer.pagina && `Página ${offer.pagina}`,
    `Linha ${offer.linha}`].filter(Boolean).join(" · ");
}

function Offers({offers}) {
  return <ul>{offers.map(offer=><li key={offer.item_id}>
    <strong>{offer.fornecedor} · {money(offer.preco_por_unidade_venda,offer.moeda)}</strong>
    <p>{[offer.descricao_original,offer.codigo,offer.marca,offer.referencia,offer.ean && `EAN ${offer.ean}`,
      offer.unidade_original,offer.embalagem,offer.quantidade!=null && `${offer.quantidade} por embalagem`,
      offer.quantidade_cotada!=null && `${offer.quantidade_cotada} cotados`].filter(Boolean).join(" · ")}</p>
    {[offer.cnpj && `CNPJ ${offer.cnpj}`,offer.frete && `Frete ${offer.frete}`,offer.validade && `Validade ${offer.validade}`,
      offer.frete_rateado!=null && `Frete rateado ${money(offer.frete_rateado,offer.moeda)}`,
      offer.impostos && `Impostos ${offer.impostos}`,
      offer.imposto_adicional!=null && `Imposto adicional ${money(offer.imposto_adicional,offer.moeda)}`,
      offer.desconto!=null && `Desconto ${money(offer.desconto,offer.moeda)}`].filter(Boolean).map(condition=>
      <p key={condition}>{condition}</p>)}
    <small>{source(offer)}</small>
  </li>)}</ul>;
}

function Recommendations({result,explain}) {
  return <article aria-labelledby="direct-results">
    <h2 id="direct-results">O que comprar de cada fornecedor</h2>
    <p>As quantidades vêm das cotações, quando informadas. Confira disponibilidade, validade e condições comerciais antes de fechar a compra.</p>
    {explain && <p>Ao pedir uma explicação, você envia à OpenAI apenas os indicadores daquela comparação. Confira a resposta com as ofertas originais.</p>}
    {!result.fornecedores.length && <p>Nenhuma recomendação com as ofertas disponíveis.</p>}
    {result.fornecedores.map(order=><section key={order.fornecedor} className="cycle-block">
      <h3>{order.fornecedor}</h3>
      <div className="scroll" tabIndex={0} role="region" aria-label={`Sugestões para ${order.fornecedor}`}>
        <table><thead><tr>{["Peça","Quantidade cotada","Preço por unidade de venda","Comparação"].map(label=>
          <th key={label} scope="col">{label}</th>)}</tr></thead>
          <tbody>{order.itens.map(({oferta,comparacao,ofertas})=><tr key={oferta.item_id}>
            <th scope="row">{oferta.descricao_original}<p>{oferta.codigo || oferta.referencia}</p></th>
            <td>{oferta.quantidade_cotada ?? "A confirmar"} {oferta.unidade_original}</td>
            <td>{money(oferta.preco_por_unidade_venda,oferta.moeda)}</td>
            <td><details><summary>Ver preços e origem</summary>
              <p>{comparacao.justificativa} {comparacao.base_comparacao==="custo_unitario_completo" &&
                money(comparacao.melhor_custo_comparado,comparacao.moeda)}</p><Offers offers={ofertas}/>
            </details>
            {explain?.({oferta,comparacao,ofertas})}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </section>)}
    {!!result.pendencias.length && <details className="cycle-block" open={!result.fornecedores.length || undefined}>
      <summary>{result.pendencias.length} {result.pendencias.length===1 ? "item a conferir" : "itens a conferir"}</summary>
      {result.pendencias.map(item=><details key={item.ofertas[0].item_id}>
        <summary>{item.produto}</summary><p>{item.motivo}</p>
        {explain?.({ofertas:item.ofertas})}
        <Offers offers={item.ofertas}/>
      </details>)}
    </details>}
    {!!result.documentos_com_condicoes.length && <details className="cycle-block">
      <summary>Condições informadas nas planilhas</summary>
      {result.documentos_com_condicoes.map(document=><section key={document.fornecedor}>
        <h3>{document.fornecedor} · {document.arquivo}</h3>
        <ul>{document.condicoes.map(evidence=><li key={`${evidence.linha}-${evidence.tipo}`}>
          {evidence.tipo} · {evidence.valor} · {evidence.aba && `Aba ${evidence.aba} · `}Linha {evidence.linha}
        </li>)}</ul>
      </section>)}
    </details>}
    {!!result.avisos.length && <details className="cycle-block" open>
      <summary>Avisos de importação</summary>
      <ul>{result.avisos.map((message,index)=><li key={index}>{message}</li>)}</ul>
    </details>}
  </article>;
}

export default function DirectComparison({compare,hosted=false,explain}) {
  const [files,setFiles]=useState([]);
  const [result,setResult]=useState(null);
  const [error,setError]=useState("");
  const nextId=useRef(0);

  function add(event) {
    const added=Array.from(event.target.files);
    event.target.value="";
    if (!added.length) return;
    const all=[...files.map(item=>item.file),...added];
    if(all.length>maxFiles) return setError("Adicione até 10 cotações.");
    if(hosted && all.reduce((sum,file)=>sum+file.size,0)>=4*1024*1024) {
      return setError("Reduza os arquivos. O envio completo deve ter até 4 MiB.");
    }
    if(added.some(file=>!/\.(pdf|xlsx|csv)$/i.test(file.name) || !file.size || file.size>maxFileBytes)) {
      return setError("Selecione arquivos PDF, XLSX ou CSV de até 10 MB cada.");
    }
    if(all.reduce((sum,file)=>sum+file.size,0)>maxTotalBytes) return setError("Envie até 20 MB em cotações.");
    setError("");
    setResult(null);
    setFiles([...files,...added.map(file=>({file,supplier:"",id:nextId.current++}))]);
  }

  function revise(next) {
    setFiles(next);
    setResult(null);
    setError("");
  }

  function submit(event) {
    event.preventDefault();
    const form=new FormData();
    for(const {file,supplier} of files) {
      form.append("cotacoes",file);
      form.append("fornecedores",supplier.trim());
    }
    setError("");
    setResult(null);
    compare(form,setResult);
  }

  return <>
    <article>
      <header><h2>Adicionar cotações</h2><a href={template} download="modelo-comparacao.csv"><Download size={16}/>Modelo CSV</a></header>
      <p>Envie uma cotação por fornecedor. Use de 2 a 10 arquivos em PDF pesquisável, XLSX ou CSV.</p>
      {hosted && <p>O limite de 4 MiB inclui arquivos, nomes dos fornecedores e dados do formulário.</p>}
      <form onSubmit={submit}>
        <label>Arquivos de cotação<input type="file" multiple accept=".pdf,.xlsx,.csv" onChange={add}/></label>
        {files.map(({file,id,supplier})=><div key={id} className="cycle-block">
          <header><strong>{file.name}</strong>
            <button type="button" aria-label={`Remover ${file.name}`} onClick={()=>revise(files.filter(item=>item.id!==id))}><X size={16}/></button>
          </header>
          <label>Fornecedor de {file.name}<input value={supplier} required maxLength={150} onChange={event=>
            revise(files.map(item=>item.id===id ? {...item,supplier:event.target.value} : item))}/></label>
        </div>)}
        {error && <p role="alert">{error}</p>}
        <footer><button className="go" disabled={files.length<2 || files.some(item=>!item.supplier.trim())}>
          <FileUp size={16}/>Comparar cotações</button></footer>
      </form>
    </article>
    {result && <Recommendations result={result} explain={explain}/>}
  </>;
}
