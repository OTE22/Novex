export function describeMetrics(s) {
  const metrics=[];
  if(s.children)metrics.push(Object.values(s.children).filter(x=>x==="started").length+" active subagents");
  if(s.last_step_ms!=null)metrics.push("Last step "+s.last_step_ms+" ms");
  if(s.context_characters!=null)metrics.push("Context "+s.context_characters+" characters");
  if(s.usage?.total_tokens!=null)metrics.push(s.usage.total_tokens+" tokens");
  if(s.usage?.cost!=null)metrics.push("Provider cost "+s.usage.cost);
  return metrics.join(" · ") || "Awaiting first step";
}
