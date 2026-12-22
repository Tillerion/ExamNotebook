import type {ReactNode} from "react"
import {ModelCapabilityBadges,type ModelCapabilityBadgesProps} from "./ModelCapabilityBadges"
import {ProviderBrandIcon,type ProviderBrandIconProps} from "./ProviderBrandIcon"

export function ModelOption({model,children,...brand}:ProviderBrandIconProps & {
  model?:ModelCapabilityBadgesProps["model"]
  children?:ReactNode
}){
  return <>
    <ProviderBrandIcon {...brand}/>
    {children}
    {model?<ModelCapabilityBadges model={model} compact showOutputTag={false}/>:<small>订阅</small>}
  </>
}
