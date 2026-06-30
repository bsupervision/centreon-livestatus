<?php
// Execute the installed, unmodified NagVis backend against Python fixture data.
require '/opt/nagvis/share/server/core/defines/global.php';
require '/opt/nagvis/share/server/core/defines/matches.php';
require '/opt/nagvis/share/server/core/functions/oldPhpVersionFixes.php';
require '/opt/nagvis/share/server/core/classes/CoreExceptions.php';
require '/opt/nagvis/share/server/core/classes/GlobalBackendInterface.php';
require '/opt/nagvis/share/server/core/classes/GlobalBackendmklivestatus.php';
$restricted = false;
function cfg($section, $key) {
    global $restricted;
    if ($key === 'socket') return getenv('LIVESTATUS_TEST_SOCKET');
    if ($key === 'timeout') return 5;
    if ($key === 'verify_tls_peer') return 1;
    if ($key === 'verify_tls_ca_path') return getenv('LIVESTATUS_TEST_CA') ?: '';
    if ($key === 'only_permitted_objects') return $restricted;
    if ($key === 'staleness_threshold') return 3;
    return 0;
}
function l($message, $values = []) { return $message; }
function check($condition, $message) {
    if (!$condition) throw new RuntimeException($message);
}
class ObjectFixture {
    public function __construct(private $name, private $description = '', private $type = 'host') {}
    public function getName() { return $this->name; }
    public function getServiceDescription() { return $this->description; }
    public function getType() { return $this->type; }
    public function hasExcludeFilters($count) { return false; }
}
class AuthFixture { public function getUser() { return 'operator'; } }
$AUTH = new AuthFixture();
$backend = new GlobalBackendmklivestatus('centreon');
$host = [[new ObjectFixture('lab')]];
$service = ['lab~~unknown'=>[new ObjectFixture('lab', 'unknown', 'service')]];
$hf = [['key'=>'host_name','op'=>'=']];
$sf = [['key'=>'host_name','op'=>'='],['key'=>'service_description','op'=>'=']];
$gf = [['key'=>'groups','op'=>'>=']];
check(count($backend->getObjects('host')) === 2, 'Host editor list');
check(count($backend->getObjects('service', 'lab')) === 5, 'Service editor list');
check($backend->getObjects('hostgroup')[0]['name2'] === 'Infrastructure', 'Hostgroup alias');
check(count($backend->getObjects('servicegroup')) === 1, 'Servicegroup editor list');
check($backend->getHostState($host,0,$hf)['lab'][STATE] === UP, 'Host state');
$router = [[new ObjectFixture('router')]];
check($backend->getHostState($router,0,$hf)['router'][STATE] === DOWN, 'Soft host state');
check($backend->getHostState($router,1,$hf)['router'][STATE] === UP, 'Hard host state');
check($backend->getServiceState($service,0,$sf)['lab~~unknown'][STATE] === UNKNOWN, 'UNKNOWN state');
$pending = ['lab~~pending'=>[new ObjectFixture('lab','pending','service')]];
check($backend->getServiceState($pending,0,$sf)['lab~~pending'][STATE] === PENDING, 'Pending state');
$critical = ['lab~~critical'=>[new ObjectFixture('lab','critical','service')]];
$details = $backend->getServiceState($critical,0,$sf)['lab~~critical'];
check($details[DOWNTIME], 'Downtime state/details query');
$counts = $backend->getHostMemberCounts($host,0,$hf)['lab']['counts'];
check($counts[PENDING]['normal'] === 1 && $counts[UNKNOWN]['normal'] === 1, 'Host service summary');
check($counts[WARNING]['ack'] === 1 && $counts[CRITICAL]['downtime'] === 1, 'Summary sub-states');
check($backend->getServiceListCounts(0, "Filter: host_name = lab\n")[OK]['normal'] === 1, 'Dynamic group summary');
$hg = [[new ObjectFixture('infra','','hostgroup')]];
$sg = [[new ObjectFixture('checks','','servicegroup')]];
check(isset($backend->getHostgroupStateCounts($hg,0,$gf)['infra']), 'Hostgroup summary');
check(isset($backend->getHostgroupStateCounts($hg,1,$gf)['infra']), 'Hard hostgroup summary');
check($backend->getServicegroupStateCounts($sg,0,$gf)['checks']['counts'][PENDING]['normal'] === 1, 'Servicegroup summary');
check($backend->getHostNamesWithNoParent() === ['router'], 'Automap roots');
check($backend->getDirectParentNamesByHostName('lab') === ['router'], 'Automap parents');
check($backend->getDirectChildNamesByHostName('router') === ['lab'], 'Automap children');
check($backend->getHostNamesInHostgroup('infra') === ['lab','router'], 'Automap group selection');
$problems = array_values(array_unique($backend->getHostNamesProblematic()));
sort($problems);
check($problems === ['lab','router'], 'Automap problems');
check($backend->getProgramStart() === 900, 'Real program start');
check($backend->getGeomapHosts('infra')[0]['lat'] === '48.85', 'Geomap coordinates');
check($backend->getDirectParentDependenciesNamesByHostName('lab') === ['router'], 'Parent dependencies');
check($backend->getDirectChildDependenciesNamesByHostName('router') === ['lab'], 'Child dependencies');
if (!getenv('LIVESTATUS_TEST_SQL_ONLY')) {
    check($backend->getContactsWithGroups()['monitor'] === ['operators'], 'Contact groups');
    $restricted = true;
    check($backend->query('column', "GET services\nColumns: description\n") === ['ok'], 'AuthUser service restriction');
    $restricted = false;
    $backend->actionAcknowledge('service','lab;critical','Investigating',true,false,false,'admin');
}
// A subsequent query proves COMMAND's single-newline framing preserves the connection.
check($backend->getProgramStart() === 900, 'Query after external command');
echo "Stock NagVis features passed\n";
