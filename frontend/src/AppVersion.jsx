import React,{useEffect,useState} from 'react';
import {loadVersion,versionLabel} from './version.js';
export default function AppVersion(){const [version,setVersion]=useState('');useEffect(()=>{let alive=true;loadVersion().then(v=>{if(alive)setVersion(v)});return()=>{alive=false}},[]);return <span title="Server version (GET /api/version)">{versionLabel(version)}</span>}
