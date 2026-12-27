<?php
// Loaded by the vcard.kallah.in entry point. Stage selection is private to the host.
declare(strict_types=1);
ini_set('display_errors', '0');
header('Cache-Control: private, no-store');
header('X-Robots-Tag: noindex, nofollow');
header('X-Frame-Options: SAMEORIGIN');
header("Content-Security-Policy: frame-ancestors 'self'; object-src 'none'; base-uri 'self'; form-action 'self'");
header('X-Content-Type-Options: nosniff');
header('Referrer-Policy: strict-origin-when-cross-origin');
function stopFront(int $status): never {
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    exit(json_encode(['error'=>$status===413?'SIZE':($status===403?'ORIGIN':'UNAVAILABLE')]));
}
$stage=trim((string)@file_get_contents(__DIR__.'/stage'));
$endpoints=['dev'=>'https://api.kallah.in/dev/api/v1/vCard/'];
if (!isset($endpoints[$stage]) || ($_SERVER['HTTP_HOST']??'')!=='vcard.kallah.in') stopFront(503);
$token=trim((string)@file_get_contents(__DIR__.'/front.key'));
if (!preg_match('/^[0-9a-f]{64}$/D',$token)) stopFront(503);
$uri=explode('?',$_SERVER['REQUEST_URI'],2)[0];
if ($uri==='/robots.txt') {header('Content-Type: text/plain');exit("User-agent: *\nDisallow: /\n");}
if ($uri==='/favicon.ico') {http_response_code(204);exit;}
if (preg_match('~^/templates/(t0(?:0[1-9]|1[0-9]|2[01]))(?:/|/index\.html)?$~D',$uri,$m)) $uri='/sample/'.$m[1];
if ($uri==='/index.php') $uri='/';
if (!preg_match('~^/(?:[a-zA-Z0-9_-]{1,48}(?:/[a-zA-Z0-9_-]{1,48}){0,5}/?)?$~D',$uri) || strlen($uri)>160) stopFront(404);
$route=trim($uri,'/');
$method=$_SERVER['REQUEST_METHOD'];
if (!in_array($method,['GET','POST','HEAD'],true)) stopFront(405);
$headers=['X-VCard-Front: '.$token,'X-VCard-IP: '.$_SERVER['REMOTE_ADDR'],'Accept: */*'];
$cookie=$_COOKIE['__Secure-kvcdev']??'';
if (is_string($cookie)&&preg_match('/^[A-Za-z0-9_-]{43}$/D',$cookie)) $headers[]='Cookie: __Secure-kvcdev='.$cookie;
$ch=curl_init($endpoints[$stage].$route);
if ($method==='POST'){
    if (($_SERVER['HTTP_ORIGIN']??'')!=='https://vcard.kallah.in' ||
        ($_SERVER['HTTP_X_VCARD']??'')!=='1' ||
        explode(';',$_SERVER['CONTENT_TYPE']??'')[0]!=='application/json') stopFront(403);
    if ((int)($_SERVER['CONTENT_LENGTH']??0)>900000) stopFront(413);
    $body=file_get_contents('php://input',false,null,0,900001);
    if ($body===false || strlen($body)>900000) stopFront(413);
    array_push($headers,'Origin: https://vcard.kallah.in','Content-Type: application/json','X-VCard: 1','Expect:');
    curl_setopt($ch,CURLOPT_POSTFIELDS,$body);
}
$received=[];
curl_setopt_array($ch,[
    CURLOPT_HTTPHEADER=>$headers, CURLOPT_PROTOCOLS=>CURLPROTO_HTTPS,
    CURLOPT_FOLLOWLOCATION=>false, CURLOPT_CONNECTTIMEOUT=>5, CURLOPT_TIMEOUT=>32,
    CURLOPT_NOBODY=>$method==='HEAD', CURLOPT_ENCODING=>'', CURLOPT_RETURNTRANSFER=>true,
    CURLOPT_HEADERFUNCTION=>function($ch,$line)use(&$received){
        $p=explode(':',$line,2);
        if(count($p)===2)$received[strtolower(trim($p[0]))]=trim($p[1]);
        return strlen($line);
    }]);
$data=curl_exec($ch);
$status=curl_getinfo($ch,CURLINFO_RESPONSE_CODE);
curl_close($ch);
if ($data===false || $status<200 || $status>=600) stopFront(502);
if ($status===302){
    $location=$received['location']??'';
    if(!str_starts_with($route,'meta/media/') || !preg_match('~^https://[a-z0-9.-]+\.(?:cdninstagram\.com|fbcdn\.net|licdn\.com)/~i',$location)) stopFront(502);
    header('Location: '.$location,true,302);
    exit;
}
if (!preg_match('~^(application/json|text/html)\b~i',$received['content-type']??'')) stopFront(502);
if (isset($received['set-cookie']) && preg_match('/^__Secure-kvcdev=([A-Za-z0-9_-]{43}|);.*Max-Age=([0-9]{1,4})$/D',$received['set-cookie'],$m)){
    header('Set-Cookie: __Secure-kvcdev='.$m[1].'; Max-Age='.min(1800,(int)$m[2]).'; Path=/; Secure; HttpOnly; SameSite=Lax');
}
http_response_code($status);
header('Content-Type: '.$received['content-type']);
echo $data;
