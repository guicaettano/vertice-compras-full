"use client";

import { useEffect, useState } from "react";
import PixmeDemand from "./pixme-demand";
import Cycles from "./cycles";
import "./compras.css";

const parentOrigin = process.env.NEXT_PUBLIC_PIXME_FRAME_ORIGIN;

export default function Compras() {
  const [embedded,setEmbedded] = useState(parentOrigin ? null : false);
  useEffect(()=>{
    function sync() {
      const params = new URL(location.href).searchParams;
      setEmbedded(Boolean(parentOrigin && window.parent !== window &&
        params.getAll("aba").at(-1)==="vendas" &&
        !["legado","agentes","ciclo"].some(key=>params.has(key))));
    }
    sync();
    window.addEventListener("popstate",sync);
    return ()=>window.removeEventListener("popstate",sync);
  },[]);

  if (embedded===null) return <main className="buy"><p role="status">Carregando o Vértice…</p></main>;
  if (embedded) return <PixmeDemand/>;
  if (process.env.PROCUREMENT_NETLIFY_BUILD==="true") {
    return <main className="buy">
      <article>
        <h1>Vértice Compras</h1>
        <p>Entre no Pixme para analisar a demanda e comparar os preços dos fornecedores.</p>
        <a className="go" href={parentOrigin+"/analise-demanda"} target="_top">Abrir no Pixme</a>
      </article>
    </main>;
  }
  return <Cycles/>;
}
